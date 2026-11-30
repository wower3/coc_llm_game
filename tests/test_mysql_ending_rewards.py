"""Opt-in real transaction recovery for source-bound ending rewards."""

import os
import unittest

from src_test.domain.game.checks import CheckConflict
from src_test.domain.game.opening import OpeningSpec
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.reward_service import reward_key
from tests import test_mysql_settlement as base
from tests.check_fixtures import SequenceRandom
from tests.context_fixtures import finish_output
from tests.test_ending_rewards import ORDERS, claim, financial_state, journey, new_room
from tests.test_encounter_rules import encounter_proposal, settle, start
from tests.test_kimball_opening import kimball_conversation, kimball_room, reward_turn, saved_state
from tests.test_mysql_turns import LostCommitResponse


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLEndingRewardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.MySQLSettlementTests.setUpClass.__func__(cls)

    @classmethod
    def cleanup_namespace(cls):
        base.MySQLSettlementTests.cleanup_namespace.__func__(cls)

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    def test_committed_rewards_replay_without_new_roll_or_payment(self):
        room = new_room(self.work)
        self.addCleanup(room.client.close)
        data = room.spec.model_dump(mode="json")
        data["characters"][0]["sheet"]["vitals"]["sanity"] = 50
        room.spec = OpeningSpec.model_validate(data)
        room.prepare()
        self.assertEqual(room.initialize().status_code, 200)
        journey(room, ORDERS[:1], damage=True)
        turn = start(room, "ending-sql")
        rng = SequenceRandom(5)
        sanity = claim(room, turn, rng, "san", "reassurance_san")
        fee = claim(room, turn, rng, "fee", "commission_fee")
        plan = encounter_proposal(turn, [sanity, fee])

        def lost():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)

        with self.assertRaises(RuntimeError):
            settle(room, turn, plan, factory=lost)
        receipt = settle(room, turn, plan)
        self.assertEqual(claim(room, turn, rng, "san", "reassurance_san").outcome, sanity.outcome)
        self.assertEqual(settle(room, turn, plan), receipt)
        self.assertEqual(financial_state(room), {"commission_escrow": 500, "wallet": 500})
        with self.work() as work:
            row = work.states.get(room.room, "gameplay", reward_key(room.character, "commission_fee"))
            self.assertEqual(row.payload["check_id"], fee.check_id)
            self.assertEqual(work.checks.get(room.room, fee.check_id).applied_state_version, receipt.state_version)
            character = work.states.get(room.room, "character", room.character).payload
            self.assertEqual(character["current"]["sheet"]["vitals"]["sanity"], 55)
        finish_output(self.work, room.room, turn.turn_id, room.player)
        another = start(room, "repeat")
        with self.assertRaises(CheckConflict):
            claim(room, another, rng, "repeat", "commission_fee")
        self.assertEqual(rng.calls, 1)

    def test_actual_confirmed_opening_and_ending_replay(self):
        room = kimball_room(self.work)
        self.addCleanup(room.client.close)
        room.prepare()
        self.assertEqual(room.initialize().status_code, 200)
        kimball_conversation(room)
        turn, plan = reward_turn(room)

        def lost():
            return MySQLUnitOfWork(lambda: LostCommitResponse(self.factory()), namespace=self.namespace)

        with self.assertRaises(RuntimeError):
            settle(room, turn, plan, factory=lost)
        receipt = settle(room, turn, plan)
        self.assertEqual(settle(room, turn, plan), receipt)
        self.assertEqual(financial_state(room), {"wallet": 1000, "commission_escrow": 0})
        sheet = saved_state(room, "character", room.character)["current"]["sheet"]
        self.assertEqual((sheet["skills"]["mythos"], sheet["vitals"]["sanity"]), (3, 55))
