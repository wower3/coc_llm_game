from contextlib import contextmanager
from copy import deepcopy
import unittest
from fastapi.testclient import TestClient
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.opening import OpeningStatus
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.entry_service import EntryService
from src_test.service.session_service import SessionService
from tests.dossier_fixtures import dossier_fixture


class EntryViewTests(unittest.TestCase):
    def setUp(self):
        self.db,self.owner,self.player,self.other,_=dossier_fixture()

    def test_one_transaction_own_controls_and_no_private_material_or_mutation(self):
        entries=[]
        @contextmanager
        def factory():
            with self.db.work() as work:entries.append(True);yield work
        before=deepcopy(self.db.data)
        view=EntryService(factory).get(self.player,'room-a')
        self.assertEqual(len(entries),1);self.assertEqual(before,self.db.data)
        self.assertEqual([v.character_id for v in view.controls],['actor-a'])
        self.assertEqual(view.session.state_version,view.opening.current_state_version)
        for secret in ('keeper_notes','D004_PRIVATE','PRIVATE_REVIEW','test-private'):
            self.assertNotIn(secret,view.model_dump_json())

    def test_existing_character_does_not_bypass_trusted_opening_receipt(self):
        view=EntryService(self.db.work).get(self.player,'room-a')
        self.assertFalse(view.opening.initialized);self.assertIsNone(view.opening.initial_state_version)
        self.assertEqual(view.opening.current_state_version,self.db.data['sessions']['room-a'].state_version)

    def test_other_actor_gets_own_controls_and_revoked_member_cannot_read(self):
        service=EntryService(self.db.work)
        self.assertEqual([v.character_id for v in service.get(self.other,'room-a').controls],['actor-b'])
        self.assertEqual(service.get(self.owner,'room-a').controls,())
        with self.assertRaises(AccessDenied):service.get(self.player,'missing-room')
        SessionService(self.db.work).remove_member(self.owner,'room-a',self.player.user_id)
        with self.assertRaises(AccessDenied):service.get(self.player,'room-a')

    def test_inconsistent_opening_scope_is_rejected_instead_of_mixed_snapshot(self):
        def wrong(work,session):
            return OpeningStatus(session_id='another-room',initialized=False,current_state_version=session.state_version)
        with self.assertRaises(ValueError):EntryService(self.db.work,opening_status_in=wrong).get(self.player,'room-a')

    def test_http_is_authenticated_no_store_and_read_only(self):
        passwords=ScryptPasswords();row=self.db.data['accounts'][self.player.user_id]
        self.db.data['accounts'][self.player.user_id]=row.model_copy(update={'password_hash':passwords.hash('entry-view-test-only')})
        auth=AuthService(self.db.work,passwords)
        headers={'Authorization':'Bearer '+auth.login(self.player.user_id,'entry-view-test-only').access_token}
        with TestClient(create_runtime_app(auth,SessionService(self.db.work),entry_service=EntryService(self.db.work))) as client:
            path='/sessions/room-a/entry-view';self.assertEqual(client.get(path).status_code,401)
            response=client.get(path,headers=headers);self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertEqual(client.post(path,headers=headers,json={}).status_code,405)
