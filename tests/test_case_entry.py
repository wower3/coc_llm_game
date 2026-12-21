from copy import deepcopy
import unittest

from fastapi.testclient import TestClient
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.jobs import JobRecord
from src_test.domain.game.storage import GameEventRecord
from src_test.domain.game.turns import CaseClosed, TurnConflict
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.entry_service import EntryService
from src_test.service.game_service import GameService
from src_test.service.harness.case_status import case_closed
from src_test.service.job_service import job_id
from src_test.service.session_service import SessionService
from tests.dossier_fixtures import dossier_fixture


class CaseEntryTests(unittest.TestCase):
    def setUp(self):
        self.db, self.owner, self.player, self.other, _ = dossier_fixture()
        self.game = GameService(self.db.work)

    def event(self, record_type='settlement_receipt', flag=1, key='closing'):
        with self.db.work() as work:
            row = work.events.append(GameEventRecord(session_id='room-a', event_id=key,
                state_version=work.sessions.get('room-a').state_version, category='world_change',
                payload={'record_type':record_type, 'turn_id':'PRIVATE_OTHER_TURN',
                         'proposal':{'ending_flag':flag, 'private_notes':'PRIVATE_ENDING'}}))
            work.commit()
        return row

    def test_only_committed_closing_receipt_changes_the_status(self):
        self.event('director_draft', key='unapproved')
        self.event(flag=0, key='ordinary')
        self.assertEqual(self.game.play_view(self.player,'room-a','actor-a')['case_status'].status,'open')
        self.event()
        before = deepcopy(self.db.data)
        view = self.game.play_view(self.player,'room-a','actor-a')
        self.assertEqual(view['case_status'].model_dump(), {'status':'closing'})
        self.assertNotIn('PRIVATE',str(view))
        entry = EntryService(self.db.work).get(self.owner,'room-a')
        self.assertEqual(entry.case_status.status,'closing')  # Readable without an assigned investigator.
        self.assertEqual(before,self.db.data)

    def test_publication_success_changes_display_without_reopening_the_case(self):
        self.event()
        self.assertEqual(self.game.play_view(self.player,'room-a','actor-a')['case_status'].status,'closing')
        with self.db.work() as work:
            work.jobs.add(JobRecord(session_id='room-a',job_id=job_id('room-a','PRIVATE_OTHER_TURN','publication'),
                turn_id='PRIVATE_OTHER_TURN',kind='publication',status='succeeded',available_at=0))
            work.commit()
        self.assertEqual(self.game.play_view(self.player,'room-a','actor-a')['case_status'].status,'closed')

    def test_new_commands_create_no_turn_or_job_but_exact_replays_still_work(self):
        version = self.db.data['sessions']['room-a'].state_version
        command = PlayerCommand(command_id='original',expected_state_version=version,message='原行动')
        original = self.game.submit(self.player,'room-a','actor-a',command)
        self.event()
        before = deepcopy(self.db.data)
        replay = self.game.submit(self.player,'room-a','actor-a',command)
        self.assertEqual(replay.turn_id,original.turn_id)
        with self.assertRaises(TurnConflict):
            self.game.submit(self.player,'room-a','actor-a',command.model_copy(update={'message':'changed'}))
        with self.assertRaises(CaseClosed):
            self.game.submit(self.player,'room-a','actor-a',PlayerCommand(
                command_id='new-command',expected_state_version=version,message='再调查一下'))
        self.assertEqual(before,self.db.data)

    def test_closure_does_not_disappear_after_four_hundred_later_events(self):
        self.event()
        with self.db.work() as work:
            for n in range(405):
                work.events.append(GameEventRecord(session_id='room-a',event_id=f'later-{n}',state_version=0,
                    category='observation',payload={'record_type':'unrelated'}))
            work.commit()
        with self.db.work() as work:
            self.assertTrue(case_closed(work,'room-a'))

    def test_closed_status_cannot_bypass_room_or_character_authorization(self):
        self.event()
        with self.assertRaises(AccessDenied):self.game.play_view(self.other,'room-a','actor-a')
        with self.assertRaises(AccessDenied):EntryService(self.db.work).get(self.player,'missing-room')
        SessionService(self.db.work).remove_member(self.owner,'room-a',self.player.user_id)
        with self.assertRaises(AccessDenied):self.game.play_view(self.player,'room-a','actor-a')

    def test_http_exposes_only_public_status_and_rejects_new_commands(self):
        self.event()
        passwords = ScryptPasswords()
        account = self.db.data['accounts'][self.player.user_id]
        self.db.data['accounts'][self.player.user_id] = account.model_copy(update={'password_hash':passwords.hash('case-test-only-password')})
        auth = AuthService(self.db.work,passwords)
        headers = {'Authorization':'Bearer '+auth.login(self.player.user_id,'case-test-only-password').access_token}
        with TestClient(create_runtime_app(auth,SessionService(self.db.work),turn_service=self.game,
                entry_service=EntryService(self.db.work))) as client:
            path = '/sessions/room-a/characters/actor-a'
            before = deepcopy(self.db.data)
            response = client.get(path+'/play-view',headers=headers)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()['case_status'],{'status':'closing'})
            self.assertNotIn('PRIVATE',response.text)
            self.assertEqual(response.headers['cache-control'],'no-store')
            entry = client.get('/sessions/room-a/entry-view',headers=headers)
            self.assertEqual(entry.json()['case_status'],{'status':'closing'})
            command = {'command_id':'blocked','expected_state_version':self.db.data['sessions']['room-a'].state_version,
                       'message':'新行动'}
            rejected = client.post(path+'/commands',headers=headers,json=command)
            self.assertEqual((rejected.status_code,rejected.json()),(409,{'error':'case_closed'}))
            self.assertEqual(before,self.db.data)
