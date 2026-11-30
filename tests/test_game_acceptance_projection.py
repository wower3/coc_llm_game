from copy import deepcopy
from unittest.mock import MagicMock
import unittest

from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.turns import ConfirmationReply
from src_test.infrastructure.database.job_repository import MySQLJobs
from src_test.service.game_service import GameService
from tests.fakes_runtime import MemoryDatabase
from tests.settlement_fixtures import seed_settlement_rooms


class GameAcceptanceProjectionTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        with self.db.work() as work:
            _,self.player,_=seed_settlement_rooms(work);work.commit()
        self.work=MagicMock(side_effect=self.db.work)
        self.game=GameService(self.work)
        self.command=PlayerCommand(command_id='projection-command',expected_state_version=2,message='调查。')

    def test_new_and_repeated_command_use_one_atomic_transaction_each(self):
        first=self.game.submit(self.player,'room-a','actor-a',self.command)
        self.assertEqual(self.work.call_count,1)
        self.assertEqual(first.processing.director,'queued')
        self.work.reset_mock()
        self.assertEqual(self.game.submit(self.player,'room-a','actor-a',self.command),first)
        self.assertEqual(self.work.call_count,1)
        self.assertEqual(len(self.db.data['turns']),1)

    def test_projection_failure_rolls_back_new_command_and_queued_job(self):
        before=deepcopy(self.db.data)
        self.game.turns.view_builder=MagicMock(side_effect=RuntimeError('projection unavailable'))
        with self.assertRaises(RuntimeError):self.game.submit(self.player,'room-a','actor-a',self.command)
        self.assertEqual(self.work.call_count,1)
        self.assertEqual(before,self.db.data)

    def test_confirmation_projection_failure_rolls_back_and_same_choice_replays_once(self):
        turn=self.game.submit(self.player,'room-a','actor-a',self.command)
        run=self.game.turns.start('room-a',turn.turn_id,expected_revision=turn.revision)
        request=self.game.turns.request_confirmation('room-a',turn.turn_id,execution_id=run.execution_id,
            expected_revision=run.revision,public_prompt='确认？')
        reply=ConfirmationReply(request_id=request.request_id,decision='confirm',expected_state_version=2)
        before=deepcopy(self.db.data)
        self.game.turns.view_builder=MagicMock(side_effect=RuntimeError('projection unavailable'))
        self.work.reset_mock()
        with self.assertRaises(RuntimeError):self.game.respond(self.player,'room-a',turn.turn_id,reply)
        self.assertEqual(self.work.call_count,1);self.assertEqual(before,self.db.data)
        self.game.turns.view_builder=self.game._view
        self.work.reset_mock()
        accepted=self.game.respond(self.player,'room-a',turn.turn_id,reply)
        self.assertEqual(self.work.call_count,1)
        self.assertEqual((accepted.status,accepted.processing.director),('ready','queued'))
        saved=deepcopy(self.db.data)
        self.work.reset_mock()
        self.assertEqual(self.game.respond(self.player,'room-a',turn.turn_id,reply),accepted)
        self.assertEqual(self.work.call_count,1);self.assertEqual(saved,self.db.data)

    def test_job_batch_is_scoped_to_room_and_turn_in_one_locked_query(self):
        work=MagicMock();work.namespace.rewrite.side_effect=lambda value:value
        repository=MySQLJobs(work);repository._execute=MagicMock(return_value=[])
        self.assertEqual(repository.for_turn_all('room-a','turn-a'),())
        repository._execute.assert_called_once()
        statement,args=repository._execute.call_args.args
        self.assertIn('session_id=%s AND turn_id=%s',statement)
        self.assertTrue(statement.endswith('FOR UPDATE'))
        self.assertEqual(args,('room-a','turn-a'))
