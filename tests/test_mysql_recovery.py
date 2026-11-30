"""Independent sessions/processes and real socket/commit faults in owned tables."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import os
import re
import subprocess
import sys
from threading import Barrier
import unittest
from uuid import uuid4

import pymysql

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.contracts import PlayerCommand
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.settlement import receipt_id
from src_test.domain.game.turns import RoomBusy, TurnConflict
from src_test.service.check_service import CheckService
from src_test.service.game_service import GameService
from src_test.service.harness.director_runner import work_id as director_id
from src_test.service.harness.narration_runner import work_id as narration_id
from src_test.service.harness.semantic_reviewer import review_work_id
from src_test.service.job_service import JobService, job_id, revised
from src_test.service.memory_service import MemoryService
from src_test.service.runtime_history import read_history, read_states
from src_test.service.session_service import SessionService
from src_test.service.settlement_service import SettlementService
from tests import test_mysql_director as storage_fixture
from tests.check_fixtures import SequenceRandom
from tests.mysql_recovery_support import RecoveryWork
from tests.settlement_fixtures import TestReviewer, occurrence, proposal, seed_settlement_rooms


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1", "explicit MySQL integration opt-in required")
class MySQLRecoveryTests(unittest.TestCase):
    setUpClass = classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace = classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work = classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def setUp(self):
        self.prefix = uuid4().hex[:12]+"-"
        self.room, self.other_room = self.prefix+"room-a", self.prefix+"room-b"
        with self.work() as work:
            self.owner, self.player, self.other = seed_settlement_rooms(work,prefix=self.prefix,actual=True)
            work.commit()
        self.game, self.jobs = GameService(self.work), JobService(self.work)
        self.command = PlayerCommand(command_id="same-command",expected_state_version=2,message="并发与进程恢复协议检查。")

    def snapshot(self, room):
        with self.work() as work:
            return (work.sessions.get(room),work.states.get(room,"progress","current"),read_states(work,room),
                read_history(work,room),work.outbox.pending(room))

    def check(self, claim):
        turn = self.jobs.context(claim).turn
        return CheckService(self.work,random_below=SequenceRandom(5,0)).resolve(claim.session_id,turn.turn_id,
            execution_id=turn.execution_id,expected_revision=turn.revision,request=CheckRequest(
                action_id="same-action",plan={"kind":"sanity","success_loss":"1","failure_loss":"1"}))

    def test_concurrent_rooms_one_disconnect_and_lost_commit_reply_preserve_isolation(self):
        start = Barrier(2)
        def submit():
            start.wait(timeout=60)
            return self.game.submit(self.player,self.room,"actor-a",self.command)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            first, second = [f.result(timeout=300) for f in futures]
        self.assertEqual(first,second)
        with self.assertRaises(RoomBusy):
            self.game.submit(self.player,self.room,"actor-a",self.command.model_copy(update={"command_id":"other"}))
        other = self.game.submit(self.player,self.other_room,"actor-a",self.command)
        self.assertNotEqual(first.turn_id,other.turn_id)
        claim_start = Barrier(2)
        def claim(worker):
            claim_start.wait(timeout=60)
            return self.jobs.claim(self.room,job_id(self.room,first.turn_id,"director"),worker_id=worker,ttl_seconds=900)
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(claim,("claim-a","claim-b")))
        self.assertEqual(sum(c is not None for c in claims),1)
        a = next(c for c in claims if c is not None)
        b = self.jobs.claim(self.other_room,job_id(self.other_room,other.turn_id,"director"),worker_id="other-room",ttl_seconds=900)
        ca, cb = self.check(a), self.check(b)
        self.assertNotEqual(ca.check_id,cb.check_id)
        def plan(check, text):
            return proposal(occurrence("same-event",None,evidence=[{"kind":"source_excerpt","id":"ex_arrival"}]),
                {"kind":"grant_knowledge","value":{"knowledge_id":"same-knowledge","source_event_id":"same-event",
                    "disclosed_text":text,"character_ids":["actor-a"]}},
                {"kind":"update_world","elapsed_minutes":1,"evidence":[{"kind":"game_event","id":"same-event"}]},
                checks=(check.check_id,))
        pa, pb = plan(ca,"room-a-approved"), plan(cb,"room-b-approved")
        review_start = Barrier(2)
        reviewer = TestReviewer(hook=lambda *args:review_start.wait(timeout=180))
        def settle(room, claim, candidate, factory, review):
            turn = self.jobs.context(claim).turn
            return SettlementService(factory,reviewer=review).settle(self.player,room,turn.turn_id,
                execution_id=turn.execution_id,expected_revision=turn.revision,proposal=candidate)
        def fault_work(kind):
            return RecoveryWork(self.factory,namespace=self.namespace,target_room=self.room,fault=kind)
        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(settle,self.room,a,pa,lambda:fault_work("disconnect_before_settlement"),reviewer)
            fb = pool.submit(settle,self.other_room,b,pb,self.work,reviewer)
            with self.assertRaises(pymysql.InterfaceError):
                fa.result(timeout=600)
            receipt_b = fb.result(timeout=600)
        with self.work() as work:
            self.assertEqual(work.sessions.get(self.room).state_version,2)
            self.assertIsNone(work.events.get(self.room,"same-event"))
            self.assertIsNone(work.events.get(self.room,receipt_id(self.room,first.turn_id)))
            self.assertIsNone(work.states.get(self.room,"knowledge","same-knowledge"))
            self.assertIsNone(work.jobs.for_turn(self.room,first.turn_id,"narration"))
            self.assertIsNone(work.checks.get(self.room,ca.check_id).applied_state_version)
            self.assertEqual(work.states.get(self.room,"character","actor-a").payload["current"]["sheet"]["vitals"]["sanity"],50)
            self.assertEqual(work.sessions.get(self.other_room).state_version,3)
            self.assertEqual(work.checks.get(self.other_room,cb.check_id).applied_state_version,3)
        with self.assertRaises(pymysql.OperationalError) as error:
            settle(self.room,a,pa,lambda:fault_work("lose_settlement_reply"),TestReviewer())
        self.assertEqual(error.exception.args[0],2013)
        # A committed receipt must be reused even if a new reviewer would reject.
        never_review = TestReviewer(verdict="reject")
        receipt_a = SettlementService(self.work,reviewer=never_review).settle(self.player,self.room,first.turn_id,
            execution_id=a.lease_id,expected_revision=1,proposal=pa)
        self.assertEqual(never_review.calls,0)
        self.assertEqual((receipt_a.state_version,receipt_b.state_version),(3,3))
        for room, check in ((self.room,ca),(self.other_room,cb)):
            with self.work() as work:
                stored = work.checks.get(room,check.check_id)
                self.assertEqual((stored.outcome,stored.request_hash,stored.sequence),(check.outcome,check.request_hash,check.sequence))
                self.assertEqual(stored.applied_state_version,3)
                self.assertEqual(work.states.get(room,"character","actor-a").payload["current"]["sheet"]["vitals"]["sanity"],49)
                self.assertEqual(work.states.get(room,"world","current").payload["elapsed_minutes"],1)
                self.assertEqual(len(work.events.list(room)),3)
                self.assertFalse(work.outbox.pending(room))
        for room, text in ((self.room,"room-a-approved"),(self.other_room,"room-b-approved")):
            known = MemoryService(self.work).knowledge_for_character(self.player,room,"actor-a")
            self.assertEqual([i.text for i in known.items],[text])
        print({"recovery_case":"concurrent_rooms_with_real_disconnect_and_lost_reply",
            "same_room_live_claims":1,"committed_once_per_room":True,"cross_room_effects":0},flush=True)

    def child(self, turn, mode, expected):
        env = dict(os.environ,COC_RUN_RECOVERY_CHILD="1",PYTHONUTF8="1")
        result = subprocess.run([sys.executable,"-m","tests.recovery_process"],
            input=json.dumps({"namespace":self.namespace.prefix,"room":self.room,"turn":turn,"mode":mode}),
            capture_output=True,text=True,encoding="utf-8",cwd=Path(__file__).resolve().parents[1],env=env,timeout=900,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
        # Only forward the existing bounded connection notice, never raw errors or prompts.
        for line in result.stderr.splitlines():
            if re.fullmatch(r"MySQL test connection failed \((2003|2013)\); reconnect \d/\d",line):
                print(line,file=sys.stderr,flush=True)
        payloads = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        self.assertEqual(result.returncode,expected,{"mode":mode,"safe_results":payloads})
        self.assertTrue(payloads,{"mode":mode,"missing_safe_result":True})
        return payloads[-1]

    def expire(self, key):
        with self.work() as work:
            work.sessions.lock(self.room)
            current = work.jobs.get(self.room,key)
            self.assertEqual(current.status,"running")
            work.jobs.save(revised(current,lease_until=work.jobs.now()-1),expected_revision=current.revision)
            work.commit()
        return current

    def test_six_real_processes_recover_unfinished_review_and_committed_output(self):
        view = self.game.submit(self.player,self.room,"actor-a",self.command)
        other_before = self.snapshot(self.other_room)
        first = self.child(view.turn_id,"crash_review",71)
        self.assertEqual(first["model_calls"],[3,1,0,0])
        self.assertEqual(first["random_calls"],2)
        with self.work() as work:
            saved_check = work.checks.for_turn(self.room,view.turn_id)[0]
            self.assertIsNone(saved_check.applied_state_version)
            self.assertEqual(work.sessions.get(self.room).state_version,2)
            self.assertEqual(len(work.events.list(self.room)),1)
            self.assertIsNone(work.jobs.for_turn(self.room,view.turn_id,"narration"))
            review = work.states.get(self.room,"director",review_work_id(view.turn_id)).payload
            self.assertEqual((review["status"],review["reserved_calls"]),("calling",1))
        old_director = self.expire(job_id(self.room,view.turn_id,"director"))
        committed = self.child(view.turn_id,"crash_commit",72)
        self.assertEqual(committed["model_calls"],[0,1,0,0])
        self.assertEqual(committed["random_calls"],0)
        replay = self.child(view.turn_id,"finish_director",0)
        self.assertEqual(replay["status"],"completed")
        self.assertEqual(replay["model_calls"],[0,0,0,0])
        self.assertEqual(replay["active_transactions"],0)
        with self.assertRaises(JobConflict):
            self.jobs.heartbeat(old_director)
        with self.work() as work:
            stored = work.checks.for_turn(self.room,view.turn_id)
            self.assertEqual(len(stored),1)
            self.assertEqual(stored[0].outcome,saved_check.outcome)
            self.assertEqual(stored[0].applied_state_version,3)
            self.assertEqual(work.states.get(self.room,"director",director_id(view.turn_id)).payload["reserved_calls"],3)
            self.assertEqual(work.states.get(self.room,"director",review_work_id(view.turn_id)).payload["reserved_calls"],2)
        settled = self.snapshot(self.room)
        approved = self.child(view.turn_id,"crash_output",73)
        self.assertEqual(approved["model_calls"],[0,0,1,1])
        with self.work() as work:
            record = work.states.get(self.room,"director",narration_id(view.turn_id)).payload
            self.assertEqual(record["groups"][0]["status"],"approved")
            self.assertFalse(work.outbox.pending(self.room))
        old_narrator = self.expire(job_id(self.room,view.turn_id,"narration"))
        # Recipient resolution happens at final commit, after authority changes.
        SessionService(self.work).assign_character(self.owner,self.room,"actor-a",self.other.user_id)
        output = self.child(view.turn_id,"crash_output_commit",74)
        self.assertEqual(output["model_calls"],[0,0,0,0])
        finish = self.child(view.turn_id,"finish_output",0)
        self.assertEqual((finish["status"],finish["model_calls"]),("completed",[0,0,0,0]))
        with self.assertRaises(JobConflict):
            self.jobs.heartbeat(old_narrator)
        with self.assertRaises(AccessDenied):
            self.game.get(self.player,self.room,view.turn_id)
        with self.work() as work:
            messages = work.outbox.pending(self.room)
            self.assertEqual(len(messages),1)
            self.assertEqual(messages[0].audience,(self.other.user_id,))
            self.assertEqual(work.states.get(self.room,"director",narration_id(view.turn_id)).payload["reserved_calls"],2)
            self.assertEqual(work.jobs.for_turn(self.room,view.turn_id,"publication").status,"queued")
            self.assertEqual(work.states.get(self.room,"character","actor-a").payload["current"]["sheet"]["vitals"]["sanity"],49)
        after = self.snapshot(self.room)
        self.assertEqual(after[:4],settled[:4])
        self.assertEqual(self.snapshot(self.other_room),other_before)
        print({"recovery_case":"six_real_worker_processes","abrupt_exit_checkpoints":[71,72,73,74],
            "saved_checks":1,"resource_debits":1,"prepared_messages":1,
            "narration_regenerated_after_approval":False,"recipient_revalidated":True,
            "publication":"queued_no_transport"},flush=True)

    def test_expired_execution_cannot_write_while_replacement_is_running(self):
        view = self.game.submit(self.player,self.room,"actor-a",self.command)
        key = job_id(self.room,view.turn_id,"director")
        old = self.jobs.claim(self.room,key,worker_id="old-test-worker",ttl_seconds=900)
        self.expire(key)
        current = self.jobs.claim(self.room,key,worker_id="replacement-test-worker",ttl_seconds=900)
        self.assertNotEqual(old.lease_id,current.lease_id)
        turn = self.jobs.context(current).turn
        random = SequenceRandom(5,0)
        with self.assertRaises(TurnConflict):
            CheckService(self.work,random_below=random).resolve(self.room,view.turn_id,execution_id=old.lease_id,
                expected_revision=turn.revision,request=CheckRequest(action_id="late-result",
                    plan={"kind":"sanity","success_loss":"1","failure_loss":"1"}))
        self.assertEqual(random.calls,0)
        with self.assertRaises(JobConflict):
            self.jobs.heartbeat(old)
        saved = self.check(current)
        self.assertEqual(self.jobs.get(self.room,key).status,"running")
        with self.work() as work:
            self.assertEqual(len(work.checks.for_turn(self.room,view.turn_id)),1)
            self.assertIsNone(saved.applied_state_version)
            self.assertEqual(work.sessions.get(self.room).state_version,2)
            self.assertEqual(len(work.events.list(self.room)),1)
        print({"recovery_case":"stale_execution_with_live_replacement","stale_result_saved":False,
            "replacement_still_running":True,"only_replacement_calculated":True},flush=True)
