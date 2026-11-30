"""One owned MySQL namespace: durable receipts, rollback and publication boundary."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from uuid import uuid4

from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.feed import FeedAcknowledgement
from src_test.service.feed_service import FeedService
from src_test.service.harness.narration_runner import NarrationRunner
from src_test.service.job_service import JobService, job_id
from src_test.service.runtime_history import read_history, read_states
from src_test.service.turn_service import TurnService
from tests import test_mysql_director as storage_fixture
from tests.director_fixtures import ScriptedDirectorModel
from tests.narration_fixtures import seed_narration


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLFeedTests(unittest.TestCase):
    setUpClass=classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    work=classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    @classmethod
    def cleanup_namespace(cls):
        storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__(cls)
        print("D001 owned namespace cleanup verified: 0 tables remain",flush=True)
        report_path=os.getenv("COC_FEED_SQL_REPORT_PATH")
        if report_path and hasattr(cls,"report_result"):
            target=Path(report_path).resolve()
            if not target.is_relative_to((Path.cwd()/".local/agent_evaluations").resolve()):
                raise ValueError("SQL report must stay in private evaluation workspace")
            target.parent.mkdir(parents=True,exist_ok=True)
            result={**cls.report_result,"owned_namespace_cleanup_remaining":0}
            with target.open("x",encoding="utf-8") as file:
                file.write(json.dumps(result,ensure_ascii=False,indent=2)+"\n")

    def test_durable_audience_receipts_atomic_publication_and_reconstruction(self):
        prefix=uuid4().hex[:12]+"-";room=prefix+"room-a"
        disclosures=[{"text":text,"character_ids":audience,"source_event_ids":["current-private-event-id"]}
            for text,audience in (("A 批准文字",["actor-a"]),("B 批准文字",["actor-b"]),("共同批准文字",["actor-a","actor-b"]))]
        _,player,other,execution,receipt=seed_narration(self.work,prefix=prefix,actual=True,disclosures=disclosures,ttl=900)
        models=(ScriptedDirectorModel([]),ScriptedDirectorModel([]))
        runner=NarrationRunner(self.work,*models);runner.ttl_seconds=900
        self.assertEqual(runner.run(execution).status,"completed")
        feed=FeedService(self.work);jobs=JobService(self.work)
        with self.work() as work:
            before=(read_states(work,room),read_history(work,room),work.sessions.get(room).state_version)
        a_first=feed.page(player,room,limit=1)
        a_second=feed.page(player,room,after_id=a_first.cursor,limit=1)
        b_items=feed.page(other,room).items
        self.assertEqual({item.payload.text for item in (*a_first.items,*a_second.items)}, {"A 批准文字","共同批准文字"})
        self.assertEqual({item.payload.text for item in b_items},{"B 批准文字","共同批准文字"})
        new=TurnService(self.work).submit(player,room,"actor-a",PlayerCommand(command_id="sql-feed-next",
            expected_state_version=receipt.state_version,message="后续程序协议输入。"))
        self.assertIsNone(jobs.claim(room,job_id(room,new.turn_id,"director"),worker_id="sql-before-ack"))
        for item in (*a_first.items,*a_second.items,*b_items[:-1]):
            actor=other if item in b_items else player
            feed.acknowledge(actor,room,item.message_id,FeedAcknowledgement(receipt_token=item.receipt_token))
        final=b_items[-1]
        @contextmanager
        def failing_work():
            with self.work() as work:
                mark=work.outbox.mark_published
                def fail_after_real_update(*args):
                    mark(*args)
                    raise RuntimeError("controlled SQL publication rollback")
                work.outbox.mark_published=fail_after_real_update
                yield work
        with self.assertRaisesRegex(RuntimeError,"controlled SQL publication rollback"):
            FeedService(failing_work).acknowledge(other,room,final.message_id,
                FeedAcknowledgement(receipt_token=final.receipt_token))
        with self.work() as work:
            self.assertEqual(work.jobs.for_turn(room,receipt.turn_id,"publication").status,"waiting")
            self.assertEqual(len(work.outbox.pending(room)),3)
        request=FeedAcknowledgement(receipt_token=final.receipt_token)
        FeedService(self.work).acknowledge(other,room,final.message_id,request)
        FeedService(self.work).acknowledge(other,room,final.message_id,request)
        self.assertIsNotNone(jobs.claim(room,job_id(room,new.turn_id,"director"),worker_id="sql-after-ack"))
        with self.work() as work:
            self.assertEqual(work.jobs.for_turn(room,receipt.turn_id,"publication").status,"succeeded")
            self.assertEqual(work.outbox.pending(room),())
            messages=work.outbox.list(room,limit=100)
            self.assertEqual(len(messages),3)
            self.assertEqual(len({message.message_id for message in messages}),3)
            self.assertEqual((read_states(work,room),read_history(work,room),work.sessions.get(room).state_version),before)
        self.assertTrue(all(item.receipt_token is None for item in FeedService(self.work).page(player,room).items))
        self.assertEqual([model.calls for model in models],[0,0])
        files=("tests/test_mysql_feed.py","src_test/service/feed_service.py","src_test/service/feed_source.py",
            "src_test/infrastructure/database/runtime_repository.py","src_test/domain/game/feed.py")
        type(self).report_result={"verification":"D001_owned_actual_MySQL_receipt_and_publication",
            "storage":"unique_owned_random_table_namespace","supplier_calls":0,"player_network_used":False,
            "approved_message_count":3,"required_client_receipts":4,"private_and_shared_audiences":True,
            "reconstruction_idempotent":True,"actual_update_rollback_preserved_pending":True,
            "next_director_blocked_before_ack":True,"next_director_claimable_after_ack":True,
            "world_state_and_history_unchanged":True,"pending_after_all_receipts":0,
            "source_sha256":{name:sha256(Path(name).read_bytes()).hexdigest() for name in files}}


if __name__ == "__main__":
    unittest.main()
