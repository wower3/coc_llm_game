"""One explicit equal-budget segment, atomically bound to a failed owned turn."""
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.continuation import ContinuationOffer
from src_test.domain.game.runtime_budget import (BudgetSegment, BudgetStart, ContinuationLedger, RuntimePolicy, RuntimeUsage)
from src_test.domain.game.turns import TurnConflict
from src_test.domain.scenario.preparation import digest
from .session_service import SessionService


ROLE_PREFIXES = ("director-", "semantic-review-", "narration-work-", "scene-condition-")


def ledger_id(turn_id): return "continuations-" + digest(turn_id)


def ledger_in(work, session_id, turn_id):
    row = work.states.get(session_id, "director", ledger_id(turn_id))
    value = ContinuationLedger.model_validate(row.payload) if row else None
    if value and (value.session_id, value.turn_id) != (session_id, turn_id):
        raise TurnConflict("continuation ledger binding changed")
    return value


def offer_in(work, turn, jobs=None):
    if turn.pending_request_id is not None or turn.status not in ("ready", "completed"):
        return None
    failed = [job for job in (jobs if jobs is not None else work.jobs.for_turn_all(turn.session_id, turn.turn_id))
              if job.status == "failed" and job.error_code not in ("actor_unavailable", "state_conflict")]
    if len(failed) != 1:
        return None
    job = failed[0]
    if (job.kind == "director") != (turn.status == "ready"):
        return None
    if job.kind in ("director", "narration"):
        from .harness.current_profiles import supports_profile
        for role in ("director", "semantic-review"):
            saved = work.states.get(turn.session_id, "director", role + "-" + digest(turn.turn_id))
            if saved is not None and not supports_profile(role, saved.payload.get("profile")):
                return None
    review = work.states.get(turn.session_id, "director", "semantic-review-" + digest(turn.turn_id))
    if job.kind == "director" and review:
        results = review.payload.get("results", [])
        if results and results[-1]["result"]["verdict"] in ("reject", "uncertain"):
            return None
    return ContinuationOffer(kind=job.kind, job_revision=job.revision)


def continuing_in(work, session_id, turn_id):
    value = ledger_in(work, session_id, turn_id)
    return value is not None and bool(value.segments)


class ContinuationService:
    def __init__(self, work_factory): self.work_factory = work_factory

    def request(self, actor, session_id, turn_id, request):
        from src_test.domain.game.director import DirectorRun
        from src_test.domain.game.review import ReviewWork
        from src_test.domain.game.narration_work import NarrationWork
        from .harness.scene_condition_agent import ConditionWork
        from .harness.runtime_budget import policy_id
        from .job_service import revised
        from .turn_service import TurnService
        models = dict(zip(ROLE_PREFIXES, (DirectorRun, ReviewWork, NarrationWork, ConditionWork)))
        with self.work_factory() as work:
            session = work.sessions.lock(session_id)
            SessionService.require_member(work, actor, session_id, owner_only=True)
            turn = work.turns.get(session_id, turn_id)
            if turn is None or turn.user_id != actor.user_id:
                raise AccessDenied("access denied")
            SessionService.require_actor(work, actor, session_id, turn.character_id)
            old = ledger_in(work, session_id, turn_id)
            previous = next((segment for segment in old.segments if (segment.kind, segment.expected_revision,
                segment.expected_job_revision) == (request.kind, request.expected_revision, request.expected_job_revision)), None) if old else None
            if previous is not None:
                return previous.segment_id
            offer = offer_in(work, turn)
            if (session is None or turn.revision != request.expected_revision or offer is None
                    or (offer.kind, offer.job_revision) != (request.kind, request.expected_job_revision)):
                raise TurnConflict("paused turn or job changed")
            if turn.status == "ready":
                TurnService._worker_turn(work, session_id, turn_id, turn.revision)
            job = work.jobs.for_turn(session_id, turn_id, request.kind)
            row = work.states.get(session_id, "director", policy_id(turn_id), for_update=True)
            policy = RuntimePolicy.model_validate(row.payload) if row else None
            if policy is not None and policy.paused_at is not None:
                raise TurnConflict("a confirmation pause cannot become a continuation")
            now = work.jobs.now()
            segment_id = "continue-" + digest([session_id, turn_id, request.kind, request.expected_revision, request.expected_job_revision])
            starts, profiles, saved_roles = {}, {}, []
            totals = {key: 0 for key in RuntimeUsage.model_fields}
            for prefix, model in models.items():
                current = work.states.get(session_id, "director", prefix + digest(turn_id), for_update=True)
                if current is None: continue
                payload = dict(current.payload)
                if (payload.get("session_id"), payload.get("turn_id")) != (session_id, turn_id):
                    raise TurnConflict("role binding changed")
                start = BudgetStart(segment_id=segment_id, **{key: payload.get(key, 0) for key in
                    ("reserved_calls", "tool_calls", "total_input_chars", "revisions", "request_count", "format_revisions")},
                    semantic_revisions=len(payload.get("applied_feedback_ids", [])))
                starts[current.entity_id] = start
                profiles[current.entity_id] = digest(payload.get("profile") or payload.get("profile_hash"))
                for key in totals: totals[key] += payload.get(key, 0)
                payload["budget_start"] = start.model_dump(mode="json")
                if prefix in ("director-", "semantic-review-") and payload["status"] in ("failed", "exhausted"):
                    payload.update(status="failed", attempt_id=None, active_call_id=None)
                saved_roles.append((current, model.model_validate(payload)))
            segment = BudgetSegment(segment_id=segment_id, actor_id=actor.user_id, kind=request.kind,
                expected_revision=request.expected_revision, expected_job_revision=request.expected_job_revision,
                job_attempts=job.attempts, started_at=now, paused_seconds_start=policy.paused_seconds if policy else 0,
                usage_start=RuntimeUsage(**totals), role_starts=starts, profile_hashes=profiles)
            ledger = ContinuationLedger(session_id=session_id, turn_id=turn_id,
                segments=(*(old.segments if old else ()), segment))
            existing = work.states.get(session_id, "director", ledger_id(turn_id), for_update=True)
            work.states.put(session_id, "director", ledger_id(turn_id), ledger.model_dump(mode="json"),
                            expected_version=existing.version if existing else None)
            for current, value in saved_roles:
                work.states.put(session_id, "director", current.entity_id, value.model_dump(mode="json"), expected_version=current.version)
            if policy is not None:
                policy = RuntimePolicy.model_validate({**policy.model_dump(), "segment": segment.model_dump(),
                    "expires_at": now + policy.limits.max_elapsed_seconds})
                work.states.put(session_id, "director", row.entity_id, policy.model_dump(mode="json"), expected_version=row.version)
            queued = revised(job, status="queued", attempts=0, error_code=None, available_at=now,
                             checkpoint_refs={**job.checkpoint_refs, "continuation_id": segment_id})
            work.jobs.save(queued, expected_revision=job.revision)
            work.commit()
            return segment_id
