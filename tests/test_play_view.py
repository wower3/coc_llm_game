from copy import deepcopy
import unittest
from fastapi.testclient import TestClient
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.contracts import PlayerCommand
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.game_service import GameService
from src_test.service.session_service import SessionService
from tests.dossier_fixtures import dossier_fixture


class PlayViewTests(unittest.TestCase):
    def setUp(self):
        self.db,self.owner,self.player,self.other,_=dossier_fixture()
        self.game=GameService(self.db.work)

    def test_same_locked_room_and_current_turn_are_read_only(self):
        before=deepcopy(self.db.data)
        value=self.game.play_view(self.player,'room-a','actor-a')
        self.assertEqual(value['schema_version'],'play-view-1')
        self.assertEqual(value['session'].state_version,self.db.data['sessions']['room-a'].state_version)
        self.assertEqual(value['current'].busy,False)
        self.assertIsNone(value['current'].turn)
        self.assertEqual(before,self.db.data)

    def test_another_actor_occupancy_never_exposes_private_turn_or_input(self):
        version=self.db.data['sessions']['room-a'].state_version
        self.game.submit(self.other,'room-a','actor-b',PlayerCommand(command_id='other',expected_state_version=version,message='PRIVATE_OTHER_INPUT'))
        value=self.game.play_view(self.player,'room-a','actor-a')
        self.assertTrue(value['current'].busy);self.assertIsNone(value['current'].turn)
        self.assertNotIn('PRIVATE_OTHER_INPUT',str(value))

    def test_owner_wrong_control_and_revoked_actor_are_denied(self):
        for actor in (self.owner,self.other):
            with self.assertRaises(AccessDenied):self.game.play_view(actor,'room-a','actor-a')
        SessionService(self.db.work).assign_character(self.owner,'room-a','actor-a',None)
        with self.assertRaises(AccessDenied):self.game.play_view(self.player,'room-a','actor-a')

    def test_http_requires_auth_and_is_no_store_read_only(self):
        passwords=ScryptPasswords();account=self.db.data['accounts'][self.player.user_id]
        self.db.data['accounts'][self.player.user_id]=account.model_copy(update={'password_hash':passwords.hash('play-view-test-only')})
        auth=AuthService(self.db.work,passwords)
        headers={'Authorization':'Bearer '+auth.login(self.player.user_id,'play-view-test-only').access_token}
        with TestClient(create_runtime_app(auth,SessionService(self.db.work),turn_service=self.game)) as client:
            path='/sessions/room-a/characters/actor-a/play-view'
            self.assertEqual(client.get(path).status_code,401)
            response=client.get(path,headers=headers);self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertEqual(client.post(path,headers=headers,json={}).status_code,405)
