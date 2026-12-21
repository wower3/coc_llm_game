from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.playtest import build_parser, resume_room_bundle
from src_test.domain.game.access import AccessDenied
from src_test.domain.scenario.releases import CreateSessionRequest, ScenarioConflict
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.dossier_fixtures import dossier_fixture


class ResumePlaytestRoomTests(unittest.TestCase):
    def setUp(self):
        self.db, self.owner, self.player, self.other, _ = dossier_fixture()
        with self.db.work() as work:
            old = ScenarioService.bound_release(work, work.sessions.get('room-a'))
        self.room = SessionService(self.db.work).create_from_release(self.owner, CreateSessionRequest(
            request_id='playtest-kimball', scenario_id=old.bundle.definition.scenario_id,
            scenario_version=old.bundle.definition.version)).session_id
        self.folder = TemporaryDirectory(prefix='coc-resume-')
        self.addCleanup(self.folder.cleanup)
        self.directory = Path(self.folder.name)
        self.login(self.owner)

    def login(self, actor):
        account = self.db.data['accounts'][actor.user_id]
        (self.directory/'account.json').write_text(json.dumps({'login':account.login}), encoding='utf-8')

    def test_original_published_binding_is_reused_without_loading_drafts_or_writes(self):
        before = deepcopy(self.db.data)
        with patch('scripts.playtest_scene_mode.load_scene_trial',side_effect=AssertionError('must not read current drafts')):
            bundle = resume_room_bundle(self.db.work,self.directory,self.room)
        with self.db.work() as work:
            original = ScenarioService.bound_release(work,work.sessions.get(self.room))
        self.assertEqual(bundle.bundle_hash,original.bundle_hash)
        self.assertEqual(before,self.db.data)

    def test_owner_cannot_resume_a_different_room_than_the_original_request(self):
        before = deepcopy(self.db.data)
        with self.assertRaises(ScenarioConflict):resume_room_bundle(self.db.work,self.directory,'room-a')
        self.assertEqual(before,self.db.data)

    def test_another_account_and_missing_account_file_cannot_bootstrap_new_state(self):
        self.login(self.player)
        before = deepcopy(self.db.data)
        with self.assertRaises(AccessDenied):resume_room_bundle(self.db.work,self.directory,self.room)
        with self.assertRaises(ScenarioConflict):resume_room_bundle(self.db.work,self.directory/'absent',self.room)
        self.assertEqual(before,self.db.data)

    def test_resume_and_savepoint_clone_are_distinct_sources(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args(['serve','--resume-room',self.room]).resume_room,self.room)
        self.assertIsNone(parser.parse_args(['serve']).resume_room)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(['serve','--savepoint-clone','--resume-room',self.room])
