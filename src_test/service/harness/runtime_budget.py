"""Read all authoritative role counters under the room lock, without double count."""

from src_test.domain.game.runtime_budget import (
    RuntimeBudgetConflict, RuntimeBudgetExceeded, RuntimeLimits, RuntimePolicy, RuntimeUsage,
)
from src_test.domain.scenario.preparation import digest

ROLE_PREFIXES = ("director-", "semantic-review-", "narration-work-", "scene-condition-")


def policy_id(turn_id):
    return "runtime-budget-" + digest(turn_id)


def increased(before, after):
    old = RuntimeUsage.model_validate({k: getattr(before, k) for k in RuntimeUsage.model_fields})
    new = RuntimeUsage.model_validate({k: getattr(after, k) for k in RuntimeUsage.model_fields})
    if any(getattr(new, k) < getattr(old, k) for k in RuntimeUsage.model_fields):
        raise RuntimeBudgetConflict("role usage cannot decrease")
    return old != new


class RuntimeBudget:
    def __init__(self, limits=None):
        self.limits = limits or RuntimeLimits()

    def allow_in(self, work, session_id, turn_id, *, candidate_key=None, candidate=None, create=False):
        # All callers already own the room lock. A policy is private execution
        # state; it must never change the world version or review input hash.
        keys=tuple(prefix+digest(turn_id) for prefix in ROLE_PREFIXES)
        if candidate_key is not None and (candidate_key not in keys or candidate is None):
            raise RuntimeBudgetConflict("unknown runtime usage owner")
        row = work.states.get(session_id, "director", policy_id(turn_id), for_update=True)
        if row is None and not create:
            return True
        if row is None:
            from src_test.service.continuation_service import ledger_in
            ledger = ledger_in(work, session_id, turn_id)
            segment = ledger.segments[-1] if ledger is not None and ledger.segments else None
            now = work.jobs.now()
            policy = RuntimePolicy(session_id=session_id, turn_id=turn_id, started_at=now,
                expires_at=(segment.started_at if segment else now)+self.limits.max_elapsed_seconds,
                limits=self.limits, segment=segment)
            work.states.put(session_id, "director", policy_id(turn_id), policy.model_dump(mode="json"))
        else:
            policy = RuntimePolicy.model_validate(row.payload)
            if (policy.session_id, policy.turn_id, policy.limits) != (session_id, turn_id, self.limits):
                raise RuntimeBudgetConflict("saved runtime policy differs; explicit maintenance required")
        totals = {k: 0 for k in RuntimeUsage.model_fields}
        for prefix in ROLE_PREFIXES:
            key = prefix + digest(turn_id)
            if key == candidate_key:
                payload = candidate.model_dump()
            else:
                record = work.states.get(session_id, "director", key)
                if record is None:
                    continue
                payload = record.payload
            if (payload.get("session_id"), payload.get("turn_id")) != (session_id, turn_id):
                raise RuntimeBudgetConflict("role budget identity disagrees")
            usage = RuntimeUsage.model_validate({k: payload[k] for k in totals})
            for k in totals:
                totals[k] += getattr(usage, k)
        if policy.segment is not None:
            for key in totals:
                totals[key] -= getattr(policy.segment.usage_start, key)
                if totals[key] < 0:
                    raise RuntimeBudgetConflict("runtime usage precedes continuation grant")
        return (policy.paused_at is None and work.jobs.now() < policy.expires_at
            and totals["reserved_calls"] <= policy.limits.max_model_calls
            and totals["tool_calls"] <= policy.limits.max_tool_calls
            and totals["total_input_chars"] <= policy.limits.max_total_input_chars)

    def require_in(self, work, session_id, turn_id):
        if not self.allow_in(work, session_id, turn_id):
            raise RuntimeBudgetExceeded("turn_budget_or_deadline")

    @classmethod
    def require_saved_in(cls, work, session_id, turn_id):
        row = work.states.get(session_id, "director", policy_id(turn_id))
        if row is not None:
            policy = RuntimePolicy.model_validate(row.payload)
            cls(policy.limits).require_in(work, session_id, turn_id)

    @staticmethod
    def pause_in(work, session_id, turn_id):
        row=work.states.get(session_id,"director",policy_id(turn_id),for_update=True)
        if row is None:return
        policy=RuntimePolicy.model_validate(row.payload)
        if policy.paused_at is not None:raise RuntimeBudgetConflict("runtime is already paused")
        changed=RuntimePolicy.model_validate({**policy.model_dump(),"paused_at":work.jobs.now()})
        work.states.put(session_id,"director",row.entity_id,changed.model_dump(mode="json"),expected_version=row.version)

    @staticmethod
    def resume_in(work, session_id, turn_id):
        row=work.states.get(session_id,"director",policy_id(turn_id),for_update=True)
        if row is None:return
        policy=RuntimePolicy.model_validate(row.payload)
        if policy.paused_at is None:return
        delay=work.jobs.now()-policy.paused_at
        if delay<0:raise RuntimeBudgetConflict("runtime clock moved backwards")
        changed=RuntimePolicy.model_validate({**policy.model_dump(),"paused_at":None,
            "paused_seconds":policy.paused_seconds+delay,"expires_at":policy.expires_at+delay})
        work.states.put(session_id,"director",row.entity_id,changed.model_dump(mode="json"),expected_version=row.version)
