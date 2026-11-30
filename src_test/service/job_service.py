"""Short-transaction leases and recovery, with no narrative routing or model calls."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.jobs import JobConflict, JobRecord
from src_test.domain.game.storage import VersionConflict
from src_test.domain.game.turns import ConfirmationRecord, TurnConflict, TurnRecord
from src_test.domain.game.checks import CheckRecord


def revised(job, **values):
    return JobRecord.model_validate({**job.model_dump(), **values, "revision": job.revision + 1})


def without_lease(job, status, **values):
    return revised(job, status=status, lease_id=None, worker_id=None, lease_until=None, **values)


def job_id(session_id, turn_id, kind):
    return "job-" + sha256(f"{session_id}\0{turn_id}\0{kind}".encode()).hexdigest()


@dataclass(frozen=True)
class RecoveryContext:
    """Internal GM context; never a player response or an unreviewed prompt."""
    job: JobRecord
    turn: TurnRecord | None
    confirmations: tuple[ConfirmationRecord, ...]
    checks: tuple[CheckRecord, ...]


class JobService:
    def __init__(self, work_factory):
        self.work_factory = work_factory

    @staticmethod
    def enqueue_in(work, turn, kind, *, input_refs=None):
        """Caller already holds the room lock. Commit with the causing change."""
        if kind != "director" and turn.status != "completed":
            raise JobConflict("post-settlement jobs require a completed turn")
        refs = input_refs if input_refs is not None else {"command_id": turn.command.command_id}
        existing = work.jobs.for_turn(turn.session_id, turn.turn_id, kind)
        if existing is not None:
            if existing.input_refs != refs:
                raise JobConflict("job input references changed")
            return existing
        result = JobRecord(session_id=turn.session_id, job_id=job_id(turn.session_id, turn.turn_id, kind),
            turn_id=turn.turn_id, kind=kind, available_at=work.jobs.now(), input_refs=refs)
        work.jobs.add(result)
        return result

    @staticmethod
    def require_director_in(work, turn):
        job = work.jobs.for_turn(turn.session_id, turn.turn_id, "director")
        if (job is None or job.status != "running" or job.lease_id != turn.execution_id
                or job.lease_until <= work.jobs.now()):
            raise JobConflict("director lease expired or was replaced")
        return job

    @staticmethod
    def pause_in(work, turn):
        from .harness.runtime_budget import RuntimeBudget
        job = JobService.require_director_in(work, turn)
        RuntimeBudget.pause_in(work,turn.session_id,turn.turn_id)
        work.jobs.save(without_lease(job, "waiting"), expected_revision=job.revision)

    @staticmethod
    def resume_in(work, turn):
        from .harness.runtime_budget import RuntimeBudget
        job = work.jobs.for_turn(turn.session_id, turn.turn_id, "director")
        if job is None or job.status != "waiting":
            raise JobConflict("director job is not waiting")
        RuntimeBudget.resume_in(work,turn.session_id,turn.turn_id)
        work.jobs.save(revised(job, status="queued", attempts=0, available_at=work.jobs.now(), error_code=None),
                       expected_revision=job.revision)

    @staticmethod
    def settle_in(work, turn, completed, *, settlement_event_id=None):
        job = JobService.require_director_in(work, turn)
        refs = {"state_version": str(completed.result_state_version)}
        if settlement_event_id is not None:
            event = work.events.get(turn.session_id, settlement_event_id)
            if (event is None or event.turn_id != turn.turn_id or event.state_version != completed.result_state_version
                    or event.payload.get("record_type") != "settlement_receipt"):
                raise JobConflict("settlement event does not match completed turn")
            refs["settlement_event_id"] = settlement_event_id
        work.jobs.save(without_lease(job, "succeeded", result_refs=refs),
                       expected_revision=job.revision)
        return JobService.enqueue_in(work, completed, "narration", input_refs={"turn_id": turn.turn_id, **refs})

    @staticmethod
    def cancel_in(work, turn):
        job = work.jobs.for_turn(turn.session_id, turn.turn_id, "director")
        if job is not None and job.status not in ("succeeded", "cancelled"):
            work.jobs.save(without_lease(job, "cancelled"), expected_revision=job.revision)

    def due(self, *, limit=100):
        with self.work_factory() as work:
            return work.jobs.due(limit=limit)

    def reconcile(self, *, limit=100):
        with self.work_factory() as work:
            missing = work.jobs.untracked(limit=limit)
        for session_id, turn_id in missing:
            self.adopt(session_id, turn_id)
        return len(missing)

    def get(self, session_id, job_id):
        with self.work_factory() as work:
            work.sessions.lock(session_id)
            return work.jobs.get(session_id, job_id)

    @staticmethod
    def _ttl(ttl_seconds):
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
            raise ValueError("lease lifetime must be between 1 and 3600 seconds")

    @staticmethod
    def _ready_turn(work, turn):
        if turn.status == "processing":
            from .turn_service import changed
            updated = changed(turn, status="ready", execution_id=None)
            work.turns.save(updated, expected_revision=turn.revision)
            return updated
        return turn

    def claim(self, session_id, job_id, *, worker_id, ttl_seconds=300,
              expected_job_revision=None, expected_turn_revision=None):
        """A stale candidate is harmless. Expired workers receive new fencing IDs."""
        from .turn_service import TurnService, changed
        self._ttl(ttl_seconds)
        with self.work_factory() as work:
            work.sessions.lock(session_id)
            job = work.jobs.get(session_id, job_id)
            if job is None:
                raise JobConflict("job does not exist")
            # All mutations first lock room; this read cannot race a sibling claim.
            turn = work.turns.get(session_id, job.turn_id)
            if turn is None:
                raise JobConflict("job turn is missing")
            if expected_job_revision is not None and (type(expected_job_revision) is not int or job.revision != expected_job_revision):
                raise JobConflict("job revision changed")
            if expected_turn_revision is not None and (type(expected_turn_revision) is not int or turn.revision != expected_turn_revision):
                raise JobConflict("turn revision changed")
            now = work.jobs.now()
            if job.status == "waiting":
                if job.kind == "publication":
                    # D-001 finishes only from authenticated client receipts.
                    return None
                if job.kind != "director" or turn.status != "waiting_input":
                    raise JobConflict("waiting job and turn differ")
                request = work.confirmations.get(session_id, turn.pending_request_id)
                if request is None or request.turn_id != turn.turn_id or request.decision is not None:
                    raise JobConflict("pending confirmation differs")
                if request.required or request.expires_at > now:
                    return None
                # Expiry is a fact about the request, never fabricated consent.
                from .harness.runtime_budget import RuntimeBudget
                RuntimeBudget.resume_in(work,session_id,turn.turn_id)
                turn = changed(turn, status="ready", pending_request_id=None)
                work.turns.save(turn, expected_revision=turn.revision - 1)
                job = revised(job, status="queued", attempts=0, available_at=now,
                    checkpoint_refs={**job.checkpoint_refs, "expired_request_id": request.request_id})
                work.jobs.save(job, expected_revision=job.revision - 1)
            expired = job.status == "running" and job.lease_until <= now
            if not expired and not (job.status == "queued" and job.available_at <= now):
                return None
            if job.kind == "director":
                if work.jobs.has_prior_output(session_id, turn.turn_id):
                    return None
                try:
                    TurnService._worker_turn(work, session_id, turn.turn_id, turn.revision)
                    if (expired and (turn.status != "processing" or turn.execution_id != job.lease_id)
                            or not expired and turn.status not in ("accepted", "ready")):
                        raise JobConflict("job and turn lifecycle differ")
                except (AccessDenied, VersionConflict) as error:
                    code = "actor_unavailable" if isinstance(error, AccessDenied) else "state_conflict"
                    self._ready_turn(work, turn)
                    work.jobs.save(without_lease(job, "failed", error_code=code), expected_revision=job.revision)
                    work.commit()
                    return None
            elif turn.status != "completed":
                raise JobConflict("post-settlement job requires a completed turn")
            if job.attempts >= job.max_attempts:
                if job.kind == "director":
                    self._ready_turn(work, turn)
                work.jobs.save(without_lease(job, "failed", error_code="retry_exhausted"), expected_revision=job.revision)
                work.commit()
                return None
            token = "run-" + uuid4().hex
            if job.kind == "director":
                updated = changed(turn, status="processing", execution_id=token)
                work.turns.save(updated, expected_revision=turn.revision)
            result = revised(job, status="running", attempts=job.attempts + 1, lease_id=token,
                worker_id=worker_id, lease_until=now + ttl_seconds, error_code=None)
            work.jobs.save(result, expected_revision=job.revision)
            work.commit()
            return result

    @staticmethod
    def _current(work, claim):
        work.sessions.lock(claim.session_id)
        job = work.jobs.get(claim.session_id, claim.job_id)
        if (job is None or job.status != "running" or job.revision != claim.revision
                or job.lease_id != claim.lease_id or job.worker_id != claim.worker_id
                or job.lease_until <= work.jobs.now()):
            raise JobConflict("job lease expired or was replaced")
        turn = work.turns.get(job.session_id, job.turn_id)
        if job.kind == "director":
            from .turn_service import TurnService
            TurnService._worker_turn(work, turn.session_id, turn.turn_id, turn.revision,
                execution_id=job.lease_id, require_execution=True)
        elif turn.status != "completed":
            raise JobConflict("post-settlement turn is not completed")
        return job, turn

    def heartbeat(self, claim, *, ttl_seconds=300, checkpoint_refs=None):
        self._ttl(ttl_seconds)
        with self.work_factory() as work:
            job, _ = self._current(work, claim)
            values = {} if checkpoint_refs is None else {"checkpoint_refs": checkpoint_refs}
            result = revised(job, lease_until=max(job.lease_until, work.jobs.now() + ttl_seconds), **values)
            work.jobs.save(result, expected_revision=job.revision)
            work.commit()
            return result

    def context(self, claim):
        with self.work_factory() as work:
            job, turn = self._current(work, claim)
            if job.kind != "director":
                return RecoveryContext(job, None, (), ())
            return RecoveryContext(job, turn, work.confirmations.for_turn(turn.session_id, turn.turn_id),
                                   work.checks.for_turn(turn.session_id, turn.turn_id))

    def retry(self, claim, *, delay_seconds=1):
        if type(delay_seconds) is not int or not 1 <= delay_seconds <= 3600:
            raise ValueError("retry delay must be between 1 and 3600 seconds")
        with self.work_factory() as work:
            job, turn = self._current(work, claim)
            if job.kind == "director":
                self._ready_turn(work, turn)
            terminal = job.attempts >= job.max_attempts
            result = without_lease(job, "failed" if terminal else "queued",
                available_at=work.jobs.now() + delay_seconds,
                error_code="retry_exhausted" if terminal else "worker_failure")
            work.jobs.save(result, expected_revision=job.revision)
            work.commit()
            return result

    def stop(self, claim):
        """Internal terminal stop. Keep private work and the room slot for maintenance."""
        with self.work_factory() as work:
            job, turn = self._current(work, claim)
            if job.kind == "director":
                self._ready_turn(work, turn)
            result = without_lease(job, "failed", error_code="worker_failure")
            work.jobs.save(result, expected_revision=job.revision)
            work.commit()
            return result

    def _finish_in(self, work, claim, *, result_refs, expected_kind):
        try:
            job, _ = self._current(work, claim)
            if job.kind != expected_kind:
                raise JobConflict("job completion kind differs")
            result = without_lease(job, "succeeded", result_refs=result_refs)
            work.jobs.save(result, expected_revision=job.revision)
            return result
        except Exception:
            work.mark_rollback_only()
            raise

    def finish_in(self, work, claim, *, result_refs):
        """Internal publication receipt. Transport/audience checks belong to D-001."""
        return self._finish_in(work, claim, result_refs=result_refs, expected_kind="publication")

    def finish_narration_in(self, work, claim, *, approved_narration_id, approved_messages, allow_empty=False):
        """Caller has reviewed disclosure; this atomically saves it and the send task."""
        try:
            job, _ = self._current(work, claim)
            if job.kind != "narration" or len(approved_messages) > 30 or not approved_messages and not allow_empty:
                raise JobConflict("narration requires reviewed messages")
            if not approved_messages:
                from src_test.domain.game.settlement import receipt_from_record
                key=job.input_refs.get("settlement_event_id")
                receipt=receipt_from_record(work.events.get(job.session_id,key)) if key else None
                if receipt is None or receipt.turn_id!=job.turn_id or receipt.proposal.disclosures:
                    raise JobConflict("only an empty approved disclosure may finish without messages")
            for message in approved_messages:
                if message.session_id != claim.session_id:
                    raise JobConflict("narration message belongs to another room")
                work.outbox.append(message)
            done = self._finish_in(work, claim, result_refs={"approved_narration_id": approved_narration_id},
                                   expected_kind="narration")
            if not approved_messages:return done,None
            publication = self.queue_publication_in(work, done,
                message_ids=tuple(message.message_id for message in approved_messages))
            return done, publication
        except Exception:
            work.mark_rollback_only()
            raise

    def requeue_failed(self, session_id, job_id, *, expected_revision):
        """Explicit server maintenance only; never silently reset retry budgets."""
        with self.work_factory() as work:
            work.sessions.lock(session_id)
            job = work.jobs.get(session_id, job_id)
            if (job is None or job.status != "failed" or type(expected_revision) is not int
                    or job.revision != expected_revision):
                raise JobConflict("failed job revision changed")
            if job.kind == "director":
                from .turn_service import TurnService
                turn = work.turns.get(session_id, job.turn_id)
                TurnService._worker_turn(work, session_id, turn.turn_id, turn.revision)
            result = revised(job, status="queued", attempts=0, error_code=None, available_at=work.jobs.now())
            work.jobs.save(result, expected_revision=job.revision)
            work.commit()
            return result

    def queue_publication_in(self, work, narration, *, message_ids):
        """Called AFTER narration review; this function does not perform review or send."""
        try:
            work.sessions.lock(narration.session_id)
            saved = work.jobs.get(narration.session_id, narration.job_id)
            if saved != narration or saved.kind != "narration" or saved.status != "succeeded":
                raise JobConflict("narration has not completed")
            if not 1 <= len(message_ids) <= 30 or len(set(message_ids)) != len(message_ids):
                raise JobConflict("publication needs unique saved messages")
            for message_id in message_ids:
                if work.outbox.get(saved.session_id, message_id) is None:
                    raise JobConflict("publication message is not saved in this room")
            turn = work.turns.get(saved.session_id, saved.turn_id)
            return self.enqueue_in(work, turn, "publication", input_refs={"narration_job_id": saved.job_id,
                **{f"message_{i}": value for i, value in enumerate(message_ids)}})
        except Exception:
            work.mark_rollback_only()
            raise

    def adopt(self, session_id, turn_id):
        """Explicit upgrade/reconciliation of B-006 turns that have no jobs yet."""
        with self.work_factory() as work:
            work.sessions.lock(session_id)
            turn = work.turns.get(session_id, turn_id)
            if turn is None:
                raise JobConflict("turn is missing")
            existing = work.jobs.for_turn(session_id, turn_id, "director")
            if existing is not None:
                return existing
            if turn.status == "processing":
                turn = self._ready_turn(work, turn)
            job = self.enqueue_in(work, turn, "director")
            if turn.status in ("waiting_input", "completed", "cancelled"):
                status = {"waiting_input": "waiting", "completed": "succeeded", "cancelled": "cancelled"}[turn.status]
                job = revised(job, status=status)
                work.jobs.save(job, expected_revision=0)
            if turn.status == "completed":
                self.enqueue_in(work, turn, "narration", input_refs={"turn_id": turn_id,
                    "state_version": str(turn.result_state_version)})
            work.commit()
            return job


class JobExecution:
    def __init__(self, service, claim):
        self.service, self.claim = service, claim

    def heartbeat(self, *, ttl_seconds=300, checkpoint_refs=None):
        self.claim = self.service.heartbeat(self.claim, ttl_seconds=ttl_seconds, checkpoint_refs=checkpoint_refs)
        return self.claim


class DurableExecutor:
    """One bounded tick, no background startup and no DB transaction across handlers."""
    def __init__(self, service, *, worker_id, handlers, ttl_seconds=300):
        self.service, self.worker_id, self.handlers = service, worker_id, dict(handlers)
        self.ttl_seconds = ttl_seconds
        self.closed = False

    def close(self):
        self.closed = True

    def run_once(self, *, limit=100):
        if self.closed:
            return False
        self.service.reconcile(limit=limit)
        for candidate in self.service.due(limit=limit):
            if self.closed:
                break
            handler = self.handlers.get(candidate.kind)
            if handler is None:
                continue
            claim = self.service.claim(candidate.session_id, candidate.job_id, worker_id=self.worker_id,
                                       ttl_seconds=self.ttl_seconds)
            if claim is None:
                continue
            execution = JobExecution(self.service, claim)
            try:
                handler(execution, self.service.context(claim))
            except Exception:
                # Raw exceptions/prompts never enter persistent diagnostic fields.
                try:
                    self.service.retry(execution.claim)
                except (JobConflict, TurnConflict, AccessDenied, VersionConflict):
                    pass  # Already finished, paused, expired or superseded.
                return True
            current = self.service.get(claim.session_id, claim.job_id)
            if current.status == "running" and current.lease_id == execution.claim.lease_id:
                # A handler must commit a finish/wait transition explicitly.
                try:
                    self.service.retry(execution.claim)
                except (JobConflict, TurnConflict, AccessDenied, VersionConflict):
                    pass
            return True
        return False
