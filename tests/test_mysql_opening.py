"""Owned real MySQL new-room path, concurrent start and actual commit faults."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
import os
import re
from threading import Barrier
import unittest
from unittest.mock import patch

import httpx

from src_test.adapter.cli import runtime_client
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.opening_service import OpeningService, RECEIPT_ID
from tests import test_mysql_director as storage_fixture
from tests.mysql_recovery_support import CommitFaultConnection
from tests.opening_fixtures import NewOpeningRoom, PASSWORD
from tests.test_runtime_client import bridge


class OpeningFaultWork(MySQLUnitOfWork):
    def __init__(self, factory, namespace, room, mode):
        if not re.fullmatch(r"coc_test_[a-f0-9]{16}_",namespace.prefix) or mode not in ("late_write","before_commit","lost_reply"):
            raise ValueError("opening faults require owned test namespace")
        super().__init__(factory,namespace=namespace)
        self.room, self.mode, self.armed = room, mode, False

    def __enter__(self):
        super().__enter__()
        if self.mode != "late_write":
            fault = "disconnect_before_settlement" if self.mode == "before_commit" else "lose_settlement_reply"
            self._connection = CommitFaultConnection(self._connection,fault,lambda:self.armed,None)
        put = self.states.put
        def checked(room, ns, entity, *args, **kwargs):
            if room == self.room and ns == "director" and entity == RECEIPT_ID:
                if self.mode == "late_write":
                    raise RuntimeError("test-only failure after all opening state writes")
                self.armed = True
            return put(room,ns,entity,*args,**kwargs)
        self.states.put = checked
        return self


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS")=="1","explicit MySQL integration opt-in required")
class MySQLOpeningTests(unittest.TestCase):
    setUpClass = classmethod(storage_fixture.MySQLDirectorTests.setUpClass.__func__)
    cleanup_namespace = classmethod(storage_fixture.MySQLDirectorTests.cleanup_namespace.__func__)
    work = classmethod(storage_fixture.MySQLDirectorTests.work.__func__)

    def fresh(self):
        fixture = NewOpeningRoom(self.work)
        self.addCleanup(fixture.client.close)
        fixture.prepare()
        return fixture

    def snapshot(self, room):
        with self.work() as work:
            return (work.sessions.get(room),tuple(work.states.list(room,ns,limit=1000)
                for ns in ("world","character","npc","inventory","progress","knowledge","director")),
                work.events.list(room), work.turns.has_history(room))

    def test_new_room_concurrent_start_http_cli_and_first_action(self):
        f = self.fresh()
        self.assertEqual(f.submit().status_code,409)
        barrier = Barrier(2)
        def initialize():
            barrier.wait(timeout=30)
            return OpeningService(self.work).initialize(f.owner,f.room,f.request)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(initialize) for _ in range(2)]
            results = [job.result(timeout=240) for job in jobs]
        self.assertEqual(results[0],results[1])
        self.assertEqual(results[0].current_state_version,1)
        before = self.snapshot(f.room)
        output = StringIO()
        with patch.object(runtime_client.getpass,"getpass",return_value=PASSWORD),redirect_stdout(output):
            code = runtime_client.main(["--server","http://testserver","--login",f.owner_login,
                "initialize","--session",f.room,"--plan-id",f.plan.plan_id,"--plan-hash",f.plan.content_hash,
                "--request-id",f.request.request_id,"--version","0"],
                client_factory=lambda **kw:httpx.Client(transport=bridge(f.client),**kw))
        self.assertEqual(code,0)
        self.assertEqual(json.loads(output.getvalue()),results[0].model_dump(mode="json"))
        self.assertEqual(before,self.snapshot(f.room))
        self.assertEqual(len(before[2]),1)
        self.assertEqual(f.client.get(f.path+"/opening/plans",headers=f.player_headers).status_code,403)
        self.assertEqual(f.submit().status_code,202)
        after_action = self.snapshot(f.room)
        self.assertEqual(f.initialize().status_code,200)
        self.assertEqual(after_action,self.snapshot(f.room))
        print({"opening":"actual_mysql_new_public_room","concurrent_initializations":2,
               "committed_openings":1,"first_action":"accepted","model_calls":0},flush=True)

    def test_late_write_socket_close_and_lost_commit_reply_reuse_receipt(self):
        f = self.fresh()
        before = self.snapshot(f.room)
        for mode in ("late_write","before_commit"):
            service = OpeningService(lambda:OpeningFaultWork(self.factory,self.namespace,f.room,mode))
            with self.assertRaises(Exception):
                service.initialize(f.owner,f.room,f.request)
            self.assertEqual(before,self.snapshot(f.room))
        lost = OpeningService(lambda:OpeningFaultWork(self.factory,self.namespace,f.room,"lost_reply"))
        with self.assertRaises(Exception):
            lost.initialize(f.owner,f.room,f.request)
        committed = self.snapshot(f.room)
        self.assertEqual(committed[0].state_version,1)
        self.assertEqual(len(committed[2]),1)
        result = OpeningService(self.work).initialize(f.owner,f.room,f.request)
        self.assertEqual(result.current_state_version,1)
        self.assertEqual(committed,self.snapshot(f.room))
        self.assertEqual(f.submit().status_code,202)
        print({"opening_faults":["late_write_rollback","actual_socket_close_rollback","committed_reply_lost"],
               "committed_openings":1,"duplicate_effects":0,"model_calls":0},flush=True)
