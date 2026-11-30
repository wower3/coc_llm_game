"""Opt-in MySQL replay of a synthetic encounter through reviewed settlement."""

import os
import unittest

from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from tests import test_mysql_settlement as base
from tests.check_fixtures import SequenceRandom
from tests.opening_fixtures import NewOpeningRoom
from tests.test_encounter_rules import FIST, calculate, configure, encounter_proposal, settle, start
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLEncounterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.MySQLSettlementTests.setUpClass.__func__(cls)

    @classmethod
    def cleanup_namespace(cls):
        base.MySQLSettlementTests.cleanup_namespace.__func__(cls)

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    def test_saved_dice_and_state_survive_real_lost_commit_response(self):
        room = NewOpeningRoom(self.work)
        self.addCleanup(room.client.close)
        configure(room)
        room.prepare()
        self.assertEqual(room.initialize().status_code, 200)
        turn = start(room, "encounter-sql")
        rng = SequenceRandom(2, 1, 0, 7, 2, 0, 6, 5, 0, 2, 2, 3)
        fist = calculate(room, turn, rng, "fist", FIST)
        fear = calculate(room, turn, rng, "fear", {"kind": "cause_sanity", "cause_id": "form"})
        self.assertEqual(calculate(room, turn, rng, "fear", {"kind": "cause_sanity", "cause_id": "form"}), fear)
        plan = encounter_proposal(turn, [fist, fear])

        def lost():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)

        with self.assertRaises(RuntimeError):
            settle(room, turn, plan, factory=lost)
        receipt = settle(room, turn, plan)
        self.assertEqual(settle(room, turn, plan), receipt)
        with self.work() as work:
            state = work.states.get(room.room, "gameplay", "encounter").payload
            self.assertEqual(state["duels"]["test_duel"]["npc_hp"], 9)
            self.assertEqual(state["investigators"][room.character]["insanity"]["bout_until_round"], 5)
            self.assertEqual(work.checks.get(room.room, fear.check_id).applied_state_version, receipt.state_version)
            sheet = work.states.get(room.room, "character", room.character).payload["current"]["sheet"]
            self.assertEqual(sheet["vitals"]["sanity"], 44)
        self.assertEqual(rng.calls, 12)
