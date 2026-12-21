"""Short-lived Director transport state across a public check confirmation."""

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from src_test.domain.scenario.preparation import digest


@dataclass(frozen=True)
class ConfirmationPrefix:
    signature: str
    messages: list
    call_id: str
    tool_ids: frozenset

    @classmethod
    def capture(cls, signature, messages, call_id, ids):
        return cls(signature, deepcopy(messages), call_id, frozenset(ids))


def confirmation_signature(scope, packet, offered, record):
    binding = scope.frame.binding
    runtime = scope.frame.data["runtime_confirmed"]
    dynamic = {"confirmed_input_choices", "current_calculations_pending_settlement"}
    stable_runtime = {key: value for key, value in runtime.items() if key not in dynamic}
    stable_packet = {key: value for key, value in packet.items()
                     if key not in {"runtime_confirmed", "current_calculations_pending_settlement", "references"}}
    stable_packet["references"] = {key: value for key, value in packet["references"].items()
                                   if key != "confirmed_checks"}
    return digest([binding.session_id, binding.turn_id, binding.release_id, binding.bundle_hash,
                   binding.state_version, record.profile.model_dump(mode="json"), stable_runtime,
                   stable_packet, scope.skill_catalog() if scope.dsh_skills else None,
                   sorted(scope.operation_skills) if scope.all_skills else None,
                   offered, record.validation_paths, record.review_feedback.model_dump(mode="json")
                   if record.review_feedback else None])


class ConfirmationPrefixes:
    def __init__(self, *, max_entries=32, ttl_seconds=300):
        self.items = OrderedDict()
        self.lock = Lock()
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def key(record):
        return record.session_id, record.turn_id, record.pending_roll_id

    def _prune(self, now):
        while self.items and next(iter(self.items.values()))[0] <= now:
            self.items.popitem(last=False)

    def save(self, record, prefix):
        key = self.key(record)
        with self.lock:
            now = monotonic()
            self._prune(now)
            self.items.pop(key, None)
            self.items[key] = (now + self.ttl_seconds, prefix)
            if len(self.items) > self.max_entries:
                self.items.popitem(last=False)

    def take(self, record):
        with self.lock:
            self._prune(monotonic())
            entry = self.items.pop(self.key(record), None)
        return entry[1] if entry is not None else None
