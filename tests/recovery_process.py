"""Explicit test subprocess. No migrations, credentials in arguments, or model API."""

import json
import os
import sys
from typing import Literal

from pydantic import Field

from src_test.config.settings import load_settings
from src_test.domain.game.contracts import Contract, RecordID
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.service.job_service import JobExecution, JobService, job_id
from tests.mysql_support import connection_attempts
from tests.mysql_recovery_support import RecoveryWork
from tests.recovery_fixtures import recovery_harness


class ChildRequest(Contract):
    namespace: str = Field(pattern=r"^coc_test_[a-f0-9]{16}_$")
    room: RecordID
    turn: RecordID
    mode: Literal["crash_review", "crash_commit", "finish_director", "crash_output", "crash_output_commit", "finish_output"]


def main():
    if os.getenv("COC_RUN_MYSQL_TESTS")!="1" or os.getenv("COC_RUN_RECOVERY_CHILD")!="1":
        print(json.dumps({"error":"explicit_test_opt_in_required"}))
        return 2
    try:
        request = ChildRequest.model_validate_json(sys.stdin.read(8193))
        namespace = RuntimeNamespace(request.namespace)
        base = connection_attempts(mysql_connection_factory(load_settings().database, read_timeout=180))
        def connect():
            connection = base()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout=180")
                return connection
            except Exception:
                connection.close()
                raise
        active, saved = [0], {}
        def checkpoint(code):
            print(json.dumps({"checkpoint":code, "model_calls":[m.calls for m in saved["models"]],
                "random_calls":saved["random"].calls}), flush=True)
            os._exit(code)
        fault = {"crash_commit":"exit_after_settlement", "crash_output_commit":"exit_after_output"}.get(request.mode)
        def work():
            return RecoveryWork(connect, namespace=namespace, target_room=request.room, fault=fault,
                checkpoint=checkpoint, active=active)
        harness, models, random = recovery_harness(work, request.mode, checkpoint=checkpoint,
            active_transactions=lambda:active[0])
        saved.update(models=models, random=random)
        kind = "narration" if "output" in request.mode else "director"
        jobs = JobService(work)
        key = job_id(request.room, request.turn, kind)
        old = jobs.get(request.room, key)
        claim = old if old.status=="succeeded" else jobs.claim(request.room, key,
            worker_id="recovery-child", ttl_seconds=900)
        if claim is None:
            raise RuntimeError("no recoverable claim")
        execution = JobExecution(jobs, claim)
        result = harness.narrator.run(execution) if kind=="narration" else harness.reviewed_director.run(execution)
        print(json.dumps({"status":result.status, "model_calls":[m.calls for m in models],
            "random_calls":random.calls, "active_transactions":active[0]}), flush=True)
        return 0
    except Exception:
        print(json.dumps({"error":"recovery_child_failed"}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
