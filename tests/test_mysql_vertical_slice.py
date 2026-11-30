"""Actual storage journey from a new room; four model roles are explicit doubles."""

import os
import unittest

from evals.vertical_slice.runner import load_registry, run_trajectory
from src_test.domain.game.access import Principal
from src_test.domain.game.contracts import PlayerCommand
from src_test.service.game_service import GameService
from src_test.service.job_service import JobService
from tests import test_mysql_director as storage_fixture
from tests.test_game_entry import settings
from tests.vertical_fixtures import models_for_journey


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLVerticalSliceTests(unittest.TestCase):
    setUpClass = classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace = classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work = classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_new_room_four_roles_repeat_and_next_turn_waits_for_publication(self):
        evidence = []
        result = run_trajectory(self.work,settings(),load_registry()["trajectories"][0],
            models_for_journey,save=lambda name,value:evidence.append(value))
        self.assertEqual(len(result["steps"]),1)
        for step in result["steps"]:
            self.assertEqual(step["status"],"completed")
            self.assertEqual(step["processing"]["narration"],"succeeded")
            self.assertEqual(step["processing"]["publication"],"queued")
            self.assertEqual((step["settlement_count"],step["prepared_messages"]),(1,1))
            self.assertTrue(step["phase_matches"] and step["audience_matches"])
        snapshot = evidence[-1]["snapshot"]
        self.assertEqual(snapshot["session"]["state_version"],2)
        self.assertEqual(len([e for e in snapshot["events"] if e["payload"].get("record_type")=="settlement_receipt"]),1)
        room = snapshot["session"]["session_id"]
        with self.work() as work:
            first = work.turns.get(room,evidence[-1]["view"]["turn_id"])
        queued = GameService(self.work).submit(Principal(user_id=first.user_id),room,first.character_id,
            PlayerCommand(command_id="next-awaits-delivery",expected_state_version=2,message="明确标注的下一轮程序控制。"))
        self.assertEqual(queued.status,"accepted")
        self.assertFalse(any(job.turn_id==queued.turn_id for job in JobService(self.work).due()))
        print({"journey":"real_mysql_new_room_four_roles","model_roles":"four_explicit_doubles",
            "settlements":1,"prepared_messages":1,"next_turn":"waits_for_publication",
            "publication":"queued_no_transport"},flush=True)
