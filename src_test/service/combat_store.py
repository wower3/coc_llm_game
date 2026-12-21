"""Combat engine persistence on the room's existing unit of work, without Demo logins."""
from contextlib import contextmanager
from copy import deepcopy
import time

from demos.combat.src import runtime
from demos.combat.src.contracts import DemoError, MAX_CALLS
from demos.combat.src.storage import fingerprint, packed
from src_test.domain.game.storage import VersionConflict
from .combat_handoff import KEY, current_combat

# Renewed at each checkpoint, longer than one permitted model request.
LEASE = runtime.TIMEOUT_SECONDS + 90


class RoomStore:
    def __init__(self, factory, room, combat_id, token=None):
        self.factory, self.room, self.id, self.token = factory, room, combat_id, token
        self.closed = False

    @contextmanager
    def edit(self):
        with self.factory() as work:
            session = work.sessions.lock(self.room)
            row = current_combat(work, self.room, lock=True)
            if (not row or row.payload["id"] != self.id or not self.token
                    or row.payload.get("lease") != self.token or session.state_version != row.payload["state_version"]):
                raise VersionConflict("stale combat task")
            data = deepcopy(row.payload)
            data["until"] = time.time() + LEASE
            yield work, data
            work.states.put(self.room, "director", KEY, data, expected_version=row.version)
            work.commit()

    def read(self):
        with self.factory() as work:
            row = current_combat(work, self.room)
            if not row or row.payload["id"] != self.id:
                raise VersionConflict("combat changed")
            return deepcopy(row.payload)

    def state(self, sid):
        data = self.read()
        return data["version"], data["state"]

    def _key(self, kind, key):
        return "battle-" + fingerprint([self.id, kind, key])

    def _get(self, kind, key):
        with self.factory() as work:
            row = work.states.get(self.room, "director", self._key(kind, key))
            return deepcopy(row.payload) if row else None

    def receipt(self, sid, command):
        row = self._get("command", command.command_id)
        if row and row["fingerprint"] != fingerprint(command.model_dump()):
            raise DemoError("同一操作编号不能用于不同内容。")
        return row and row.get("response")

    def begin(self, sid, command):
        key = self._key("command", command.command_id)
        with self.edit() as (work, _):
            old = work.states.get(self.room, "director", key, for_update=True)
            if not old:
                work.states.put(self.room, "director", key, {"fingerprint":fingerprint(command.model_dump())})

    def has_evidence(self, sid, slot):
        return self._get("evidence", slot) is not None

    def save(self, sid, version, state, *, complete=None, cancel_ref=None):
        with self.edit() as (work, data):
            if data["version"] != version:
                raise VersionConflict("combat changed")
            if cancel_ref and work.states.get(self.room, "director", self._key("evidence", cancel_ref)):
                raise DemoError("骰点已保存，请继续处理。")
            data.update(version=version+1, state=state, status="active")
            if complete:
                ids, response = complete
                for cid in set(ids):
                    key = self._key("command", cid)
                    row = work.states.get(self.room, "director", key, for_update=True)
                    if row:
                        work.states.put(self.room, "director", key, {**row.payload, "response":response},
                                        expected_version=row.version)
                if state.get("approved_ending"):
                    from .combat_return import finish_in
                    finish_in(work,self.room,data)
        self.closed = data["status"] == "returned"
        return version+1

    def once(self, sid, slot, shape, generate):
        key = self._key("evidence", slot)
        with self.edit() as (work, _):
            row = work.states.get(self.room, "director", key, for_update=True)
            if row:
                if row.payload["shape"] != fingerprint(shape):
                    raise DemoError("已有执行结果与本次请求不符。")
                return deepcopy(row.payload["value"])
            value = generate()
            work.states.put(self.room, "director", key, {"shape":fingerprint(shape), "value":value})
            return value

    def calls(self, sid):
        return self.read().get("calls", 0)

    def last_input_tokens(self, sid, work_id):
        key, count = self.read().get("last_input", [None, 0])
        return count if key == work_id else 0

    def reserve(self, job):
        with self.edit() as (_, data):
            scope = [job["id"], job["segment"]]
            count = data.get("segment_calls", 0) if data.get("scope") == scope else 0
            if count >= MAX_CALLS:
                raise DemoError("本段模型额度已用完，可继续处理。", 429)
            data.update(scope=scope, segment_calls=count+1, calls=data.get("calls", 0)+1)


class RoomAgent(runtime.Agent):
    """Use the existing combat prompts and tool dispatch with private room checkpoints."""
    def __init__(self, *args, **kwargs):
        from .combat_ending import REVIEW, TOOLS
        super().__init__(*args, **kwargs)
        self.profile = fingerprint([self.profile, TOOLS, REVIEW])

    def respond(self, sid, work):
        slot = f"model_{work['id']}_{work['iteration']}"
        shape = [work["messages"], self.profile]
        previous = self.store._get("evidence", slot)
        if previous:
            if previous["shape"] != fingerprint(shape):
                raise DemoError("当前请求与已保存的主持结果不一致。")
            return previous["value"]
        from .combat_ending import TOOLS
        tools = TOOLS if work["request_kind"]=="action" else runtime.TOOL_SETS[work["request_kind"]]
        required = work.get("presented_decision", {}).get("tool")
        if required and work["request_kind"] == "action" and work["iteration"] != "summary":
            tools = tuple(t for t in (*TOOLS, runtime.opening.ASSESS)
                          if t["function"]["name"] == required)
        self.store.reserve(work)
        try:
            reply = self.model.respond(work["messages"], tools)
        except Exception:
            raise DemoError("主持请求未完成，进度已保存。", 503) from None
        with self.store.edit() as (_, data):
            data["last_input"] = [work["id"], reply.input_tokens or 0]
        result = {"role":"assistant", "content":reply.content or "", "tool_calls":[
            {"id":c.id, "type":"function", "function":{"name":c.name,"arguments":packed(c.arguments)}}
            for c in reply.tool_calls]}
        if reply.reasoning_content:
            result["reasoning_content"] = reply.reasoning_content
        return self.store.once(sid, slot, shape, lambda:result)
