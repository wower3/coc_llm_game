"""New reply capability with real storage, independent review and unchanged facts."""

import os
import unittest

from evals.vertical_slice.runner import load_registry, run_trajectory
from src_test.service.runtime_history import read_states
from tests import test_mysql_director as storage_fixture
from tests.reply_fixtures import reply_models
from tests.test_game_entry import settings


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLReviewedReplyTests(unittest.TestCase):
    setUpClass=classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace=classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work=classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def test_context_reply_has_reviewed_output_and_receipt_but_no_new_world_facts(self):
        before=[];evidence=[]
        def models(f,case):
            with self.work() as work:
                before.extend(r.model_dump(mode="json") for r in read_states(work,f.room,
                    namespaces=("world","character","npc","inventory","progress","knowledge")))
            return reply_models(f,case)
        result=run_trajectory(self.work,settings(),load_registry()["trajectories"][1],models,
                              save=lambda name,value:evidence.append(value))
        step=result["steps"][0]
        self.assertEqual(step["status"],"completed")
        self.assertEqual(step["processing"]["publication"],"queued")
        self.assertEqual((step["settlement_count"],step["prepared_messages"]),(1,1))
        snapshot=evidence[0]["snapshot"]
        self.assertEqual(before,[s for s in snapshot["states"] if s["namespace"]!="director"])
        self.assertEqual([e["payload"].get("record_type") for e in snapshot["events"]],
                         ["progress_revision","settlement_receipt"])
        receipt=snapshot["events"][-1]["payload"]
        self.assertEqual(receipt["proposal"]["steps"],[])
        self.assertEqual(receipt["proposal"]["check_ids"],[])
        self.assertEqual(receipt["proposal"]["disclosures"][0]["context_basis"],"current_turn")
        self.assertEqual(snapshot["session"]["state_version"],2)
        self.assertTrue(step["audience_matches"])
        print({"case":"reviewed_context_reply_real_mysql","world_fact_changes":0,"new_occurrences":0,
            "receipts":1,"approved_messages":1,"publication":"queued_no_transport","real_model_calls":0},flush=True)
