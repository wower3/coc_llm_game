"""Turn-local capability state. Only validated intents survive a worker change."""
from copy import deepcopy
from dataclasses import dataclass

from src_test.domain.game.director import DirectorConflict, DirectorToolState, PreparedIntent
from src_test.domain.scenario.preparation import digest

from .atomic_tools import BasicNPCCondition, ValueRequest
from .event_references import project_event_references
from .model_messages import encoded
from .short_actions import operation_ref
from .short_tools import PrepareProgress, PrepareState
from .tool_contracts import action_declarations


_INTENTS = {
    "modify_value": ValueRequest,
    "prepare_state": PrepareState,
    "prepare_condition_change": BasicNPCCondition,
    "prepare_progress": PrepareProgress,
}


def _binding(frame, record):
    return digest([record.session_id, record.turn_id, record.character_id, record.base_state_version,
                   frame.binding.release_id, record.bundle_hash, record.profile.content_hash])


def snapshot(scope, record, operations=None):
    if not (scope.loaded or scope.prepared or scope.memory_sources):
        return None
    intents = {}
    for ref, (name, intent) in scope.prepared.items():
        destination = None
        if name == "modify_value":
            destination, intent = intent
        intents[ref] = PreparedIntent(name=name, destination=destination, arguments=intent.model_dump(mode="json"))
    if operations is None:
        operations = record.tool_state.last_operations if record.tool_state else ()
    return DirectorToolState(binding=_binding(scope.frame, record), loaded=tuple(sorted(scope.loaded)),
                             prepared=intents, memory_sources=scope.memory_sources, last_operations=operations)


def restore(scope, state):
    if not set(state.loaded) <= scope.available:
        raise DirectorConflict("saved skill no longer available")
    for name in state.loaded:
        scope.skill_actions.update(action_declarations(scope._skill_tool_declarations(name)))
    scope.loaded.update(state.loaded)
    for ref, saved in state.prepared.items():
        request = _INTENTS[saved.name].model_validate(saved.arguments)
        target = saved.destination
        if ((target is not None) != (saved.name == "modify_value")
                or operation_ref(saved.name, request, target) != ref):
            raise DirectorConflict("saved operation differs from its reference")
        scope.prepared[ref] = (saved.name, (target, request) if target else request)
    for ref, source in state.memory_sources.items():
        scope.memory_sources[ref] = source.model_dump(mode="json")
        scope.memory_refs[source.kind, source.id, source.content_hash] = ref


@dataclass(frozen=True, repr=False)
class ReviewBranch:
    """One open proposal call. Its provider transcript never enters a work row."""
    proposal_hash: str
    messages: tuple
    tools: tuple
    call_id: str | None

    def closed(self, content):
        response = {"role": "tool", "tool_call_id": self.call_id} if self.call_id else {"role": "user"}
        return [*deepcopy(self.messages), {**response, "content": content}]


def remember(record, call, payload, frame):
    # Recovery stores structured tool I/O only, never the provider conversation.
    data = {"tool": call.name, "arguments": call.arguments, "response": payload}
    return (*record.tool_history, encoded(project_event_references(data, frame.event_reference_aliases)))


class TurnScope:
    """Owned by one review loop, never shared between workers, rooms or turns."""

    def __init__(self):
        self.live = None
        self.branch = None

    def capture(self, record, messages, tools, call_id=None):
        self.branch = ReviewBranch(record.staged_proposal.content_hash, deepcopy(tuple(messages)),
                                   deepcopy(tuple(tools)), call_id)

    def acquire(self, frame, record, create):
        state = record.tool_state
        if state and state.binding != _binding(frame, record):
            raise DirectorConflict("saved tools belong to another turn or release")
        if self.live is not None and snapshot(self.live, record) == state:
            self.live.frame = frame
        else:
            self.live = create(frame)
            if state:
                restore(self.live, state)
        return self.live


def resume_notice(state, frame):
    """A rebuilt packet needs usable refs even when the transport prefix was lost."""
    lines = ["## 本回合可继续使用的工具记录"]
    if state.loaded:
        lines.append("已加载指引：" + "、".join(name.replace("_", "-") for name in state.loaded))
    if state.prepared:
        lines.append("下列操作尚未执行。只在 operations 中列出本版采用的引用。")
        for ref, intent in state.prepared.items():
            args = project_event_references(intent.arguments, frame.event_reference_aliases)
            mark = "（上版采用）" if ref in state.last_operations else ""
            lines.append(f"{ref}{mark} {intent.name} {encoded(args)}")
    return "\n".join(lines)
