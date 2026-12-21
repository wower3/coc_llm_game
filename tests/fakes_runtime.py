"""Transactional in-memory ports for application tests, never runtime storage."""

from copy import deepcopy
from types import SimpleNamespace
import time

from src_test.domain.game.storage import RollbackOnlyError, StateRecord, VersionConflict
from src_test.domain.game.turns import RoomBusy, TurnConflict
from src_test.domain.game.checks import CheckConflict
from src_test.domain.game.jobs import JobConflict
from src_test.domain.scenario.preparation import PreparationConflict
from src_test.domain.scenario.releases import ScenarioConflict


class MemoryDatabase:
    def __init__(self):
        self.data = {name: {} for name in ("accounts", "tokens", "sessions", "members", "controls", "states",
                                          "turns", "slots", "confirmations", "checks", "jobs", "outbox", "events",
                                          "preparations", "preparation_results", "releases", "session_bindings", "published",
                                          "scenario_drafts", "scenario_draft_revisions", "scenario_draft_confirmations",
                                          "scenario_authoring_receipts")}
        self.clock = time.time
        self.active_works = 0

    def work(self):
        return MemoryWork(self)


class MemoryWork:
    def __init__(self, database):
        self.database = database

    def __enter__(self):
        self.database.active_works += 1
        self.data = deepcopy(self.database.data)
        self.locks = []
        self.rollback_only = False
        self.accounts = SimpleNamespace(
            add=lambda row: self._insert("accounts", row.user_id, row),
            get=lambda key, **kwargs: self.data["accounts"].get(key),
            by_login=lambda login: next((a for a in self.data["accounts"].values() if a.login == login), None))
        self.auth_sessions = SimpleNamespace(
            add=lambda row: self._insert("tokens", row.token_digest, row),
            get=lambda key: self.data["tokens"].get(key),
            delete=lambda key: self.data["tokens"].pop(key, None))
        self.sessions = SimpleNamespace(
            add=lambda row: self._insert("sessions", row.session_id, row),
            get=lambda key: self.data["sessions"].get(key), lock=self._lock, advance_version=self._advance_version)
        self.members = SimpleNamespace(
            get=lambda room, user: self.data["members"].get((room, user)),
            save=lambda row: self.data["members"].__setitem__((row.session_id, row.user_id), row),
            list=lambda room: tuple(m for m in self.data["members"].values() if m.session_id == room and m.active))
        self.controls = SimpleNamespace(
            list=lambda room: tuple(sorted((c for c in self.data["controls"].values()
                if c.session_id == room), key=lambda c: c.character_id)),
            add=lambda row: self._insert("controls", (row.session_id, row.character_id), row),
            get=lambda room, char: self.data["controls"].get((room, char)),
            assign=self._assign, release_all=self._release_all,
            for_user=lambda room, user: tuple(c for c in self.data["controls"].values()
                                              if c.session_id == room and c.controller_user_id == user))
        self.states = SimpleNamespace(put=self._state, list=self._list_states,
            get=lambda room, ns, entity, **kwargs: deepcopy(self.data["states"].get((room, ns, entity))))
        self.turns = SimpleNamespace(
            player_actions=self._player_actions,
            has_history=lambda room: any(r == room for r, _ in self.data["turns"]),
            add=self._add_turn, get=lambda room, turn: deepcopy(self.data["turns"].get((room, turn))),
            by_command=lambda room, command: deepcopy(next((t for (r, _), t in self.data["turns"].items()
                if r == room and t.command.command_id == command), None)),
            active=lambda room: deepcopy(self.data["turns"].get((room, self.data["slots"].get(room)))),
            save=self._save_turn, claim_slot=self._claim_slot, release_slot=self._release_slot)
        self.confirmations = SimpleNamespace(
            add=lambda row: self._insert("confirmations", (row.session_id, row.request_id), deepcopy(row)),
            get=lambda room, request: deepcopy(self.data["confirmations"].get((room, request))),
            answer=self._answer,
            for_turn=lambda room, turn: tuple(deepcopy(c) for c in self.data["confirmations"].values()
                if c.session_id == room and c.turn_id == turn))
        self.checks = SimpleNamespace(add=self._add_check,
            get=lambda room, key: deepcopy(self.data["checks"].get((room, key))),
            by_action=lambda room, turn, action: deepcopy(next((c for c in self.data["checks"].values()
                if c.session_id == room and c.turn_id == turn and c.request.action_id == action), None)),
            for_turn=lambda room, turn: tuple(deepcopy(c) for c in sorted(self.data["checks"].values(), key=lambda c: c.sequence)
                if c.session_id == room and c.turn_id == turn), mark_applied=self._mark_check_applied)
        self.jobs = SimpleNamespace(now=lambda: int(self.database.clock()),
            add=self._add_job, get=lambda room, key: deepcopy(self.data["jobs"].get((room, key))),
            for_turn=lambda room, turn, kind: deepcopy(next((j for j in self.data["jobs"].values()
                if j.session_id == room and j.turn_id == turn and j.kind == kind), None)),
            for_turn_all=lambda room, turn: tuple(deepcopy(j) for j in self.data["jobs"].values()
                if j.session_id == room and j.turn_id == turn),
            save=self._save_job, due=self._due_jobs, untracked=self._untracked_jobs,
            has_prior_output=self._has_prior_output)
        self.outbox = SimpleNamespace(append=self._append_outbox,
            get=lambda room, key: deepcopy(self.data["outbox"].get((room, key))),
            list=self._list_outbox, pending=self._pending_outbox,
            mark_published=self._mark_published)
        self.events = SimpleNamespace(append=self._append_event,
            get=lambda room, key: deepcopy(self.data["events"].get((room, key))),
            list=self._list_events, recent=self._recent_events)
        self.preparations = SimpleNamespace(now=lambda: int(self.database.clock()),
            list=lambda owner,after_id='',limit=50:tuple(deepcopy(t) for key,t in sorted(self.data['preparations'].items())
                if t.owner_user_id==owner and key>after_id)[:limit],
            owner=lambda key: self.data["preparations"][key].owner_user_id if key in self.data["preparations"] else None,
            add=self._add_preparation, get=lambda key: deepcopy(self.data["preparations"].get(key)),
            by_request=lambda user, key: deepcopy(next((t for t in self.data["preparations"].values()
                if t.owner_user_id == user and t.request.request_id == key), None)),
            save=self._save_preparation, due=self._due_preparations,
            result=lambda task, key: deepcopy(self.data["preparation_results"].get((task, key))),
            results=lambda task: tuple(deepcopy(row) for (key, _), row in self.data["preparation_results"].items() if key == task),
            add_result=lambda row: self._insert("preparation_results", (row.task_id, row.step_key), deepcopy(row)))
        self.releases=SimpleNamespace(now=lambda:int(self.database.clock()),add=self._add_release,
            get=lambda owner,scenario,version:deepcopy(next((r for r in self.data["releases"].values()
                if r.imported_by_user_id==owner and (r.bundle.definition.scenario_id,r.bundle.definition.version)==(scenario,version)),None)),
            by_id=lambda key:deepcopy(self.data["releases"].get(key)),
            list=lambda owner,**kwargs:tuple(deepcopy(r) for r in self.data["releases"].values() if r.imported_by_user_id==owner)[:kwargs.get("limit",100)])
        self.session_bindings=SimpleNamespace(add=self._add_binding,
            get=lambda key:deepcopy(self.data["session_bindings"].get(key)),
            by_request=lambda owner,key:deepcopy(next((b for b in self.data["session_bindings"].values()
                if b.owner_user_id==owner and b.request_id==key),None)))
        from tests.fakes_authoring import MemoryAuthoring
        self.authoring=MemoryAuthoring(self)
        return self

    def _add_release(self,row):
        if any(r.imported_by_user_id==row.imported_by_user_id and r.bundle.definition.scenario_id==row.bundle.definition.scenario_id
               and r.bundle.definition.version==row.bundle.definition.version for r in self.data["releases"].values()):
            raise ScenarioConflict("version already exists")
        self._insert("releases",row.release_id,deepcopy(row))

    def _list_states(self, room, namespace, *, after_entity_id="", limit=100):
        from src_test.infrastructure.database.runtime_repository import page
        page(limit)
        return tuple(deepcopy(row) for (r, ns, key), row in sorted(self.data["states"].items())
                     if r == room and ns == namespace and key > after_entity_id)[:limit]

    def _append_event(self, row):
        if row.sequence is not None:
            raise ValueError("sequence is assigned by storage")
        result = row.model_copy(update={"sequence": len(self.data["events"]) + 1})
        self._insert("events", (row.session_id, row.event_id), deepcopy(result))
        return deepcopy(result)

    def _list_events(self, room, *, after_sequence=0, limit=100):
        from src_test.infrastructure.database.runtime_repository import page
        page(limit, after_sequence)
        return tuple(deepcopy(row) for row in sorted(self.data["events"].values(), key=lambda row: row.sequence)
                     if row.session_id == room and row.sequence > after_sequence)[:limit]

    def _recent_events(self, room, *, limit=100):
        from src_test.infrastructure.database.runtime_repository import page
        page(limit)
        return tuple(deepcopy(row) for row in sorted(self.data["events"].values(), key=lambda row: row.sequence)
                     if row.session_id == room)[-limit:]

    def _add_binding(self,row):
        if any(b.owner_user_id==row.owner_user_id and b.request_id==row.request_id for b in self.data["session_bindings"].values()):
            raise ScenarioConflict("room request already exists")
        self._insert("session_bindings",row.session_id,deepcopy(row))

    def _add_preparation(self, row):
        if any(t.owner_user_id == row.owner_user_id and t.request.request_id == row.request.request_id
               for t in self.data["preparations"].values()):
            raise PreparationConflict("request id already exists")
        self._insert("preparations", row.task_id, deepcopy(row))

    def _save_preparation(self, row, *, expected_revision):
        old = self.data["preparations"][row.task_id]
        if old.revision != expected_revision or row.revision != expected_revision + 1 or old.request_hash != row.request_hash:
            raise PreparationConflict("preparation revision changed")
        self.data["preparations"][row.task_id] = deepcopy(row)

    def _due_preparations(self, *, limit=20):
        now = int(self.database.clock())
        return tuple(t.task_id for t in self.data["preparations"].values()
            if t.status == "queued" and t.available_at <= now
            or t.status == "processing" and t.lease_until <= now)[:limit]

    def _append_outbox(self, row):
        if row.sequence is not None:
            raise ValueError("outbox sequence is assigned by storage")
        row = row.model_copy(update={"sequence":len(self.data["outbox"])+1})
        self._insert("outbox", (row.session_id, row.message_id), row)
        return row

    def _list_outbox(self, room, *, after_sequence=0, limit=100):
        from src_test.infrastructure.database.runtime_repository import page
        page(limit, after_sequence)
        return tuple(deepcopy(row) for row in sorted(self.data["outbox"].values(), key=lambda row: row.sequence)
            if row.session_id == room and row.sequence > after_sequence)[:limit]

    def _pending_outbox(self, room, *, limit=100):
        return tuple(row for row in self._list_outbox(room, limit=1000)
            if (room, row.message_id) not in self.data["published"])[:limit]

    def _mark_published(self, room, key):
        if (room, key) not in self.data["outbox"]:
            raise VersionConflict("outbox message is absent")
        self.data["published"][(room, key)] = True

    def _add_job(self, row):
        if any(j.session_id == row.session_id and j.turn_id == row.turn_id and j.kind == row.kind
               for j in self.data["jobs"].values()):
            raise JobConflict("job already exists")
        self._insert("jobs", (row.session_id, row.job_id), deepcopy(row))

    def _save_job(self, row, *, expected_revision):
        key = (row.session_id, row.job_id)
        if self.data["jobs"][key].revision != expected_revision or row.revision != expected_revision + 1:
            raise JobConflict("job revision changed")
        self.data["jobs"][key] = deepcopy(row)

    def _due_jobs(self, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid limit")
        now = int(self.database.clock())
        return tuple(deepcopy(j) for j in sorted(self.data["jobs"].values(),
            key=lambda j: (j.available_at, j.session_id, j.job_id))
            if (j.status == "queued" and j.available_at <= now
            or j.status == "running" and j.lease_until <= now
            or j.status == "waiting" and self._waiting_expired(j, now))
            and (j.kind != "director" or not self._has_prior_output(j.session_id, j.turn_id)))[:limit]

    def _has_prior_output(self, room, turn):
        return any(j.session_id == room and j.turn_id != turn and j.kind in ("narration", "publication")
            and j.status not in ("succeeded", "cancelled") for j in self.data["jobs"].values())

    def _waiting_expired(self, job, now):
        turn = self.data["turns"][(job.session_id, job.turn_id)]
        request = self.data["confirmations"].get((job.session_id, turn.pending_request_id))
        return request is not None and request.decision is None and request.expires_at <= now

    def _untracked_jobs(self, *, limit=100):
        return tuple((t.session_id, t.turn_id) for t in self.data["turns"].values()
            if t.status in ("accepted", "ready", "processing", "waiting_input")
            and not any(j.session_id == t.session_id and j.turn_id == t.turn_id and j.kind == "director"
                        for j in self.data["jobs"].values()))[:limit]

    def _add_check(self, row):
        if any(c.session_id == row.session_id and c.turn_id == row.turn_id and c.request.action_id == row.request.action_id
               for c in self.data["checks"].values()):
            raise CheckConflict("action already exists")
        result = row.model_copy(update={"sequence": len(self.data["checks"]) + 1})
        self._insert("checks", (row.session_id, row.check_id), deepcopy(result))
        return deepcopy(result)

    def _mark_check_applied(self, room, check_id, state_version):
        key = (room, check_id)
        current = self.data["checks"][key]
        if current.applied_state_version is not None:
            raise CheckConflict("already applied")
        self.data["checks"][key] = current.model_copy(update={"applied_state_version": state_version})

    def _player_actions(self, room, user, *, limit, offset):
        from datetime import datetime, timedelta
        rows = [(index, row) for index, row in enumerate(self.data["turns"].values())
                if row.session_id == room and row.user_id == user and not row.turn_id.startswith("post-combat-")]
        return tuple({"turn_id": row.turn_id, "command_id": row.command.command_id,
            "character_id": row.character_id, "base_state_version": row.command.expected_state_version,
            "text": row.command.message,
            "submitted_at": (datetime(2000, 1, 1) + timedelta(microseconds=index)).isoformat(timespec="microseconds")}
            for index, row in list(reversed(rows))[offset:offset + limit])

    def _add_turn(self, row):
        if any(t.session_id == row.session_id and t.command.command_id == row.command.command_id
               for t in self.data["turns"].values()):
            raise TurnConflict("command id already exists")
        self._insert("turns", (row.session_id, row.turn_id), deepcopy(row))

    def _save_turn(self, row, *, expected_revision):
        key = (row.session_id, row.turn_id)
        if self.data["turns"][key].revision != expected_revision or row.revision != expected_revision + 1:
            raise TurnConflict("turn revision changed")
        self.data["turns"][key] = deepcopy(row)

    def _claim_slot(self, room, turn):
        if self.data["slots"].get(room) is not None:
            raise RoomBusy("room busy")
        self.data["slots"][room] = turn

    def _release_slot(self, room, turn):
        if self.data["slots"].get(room) != turn:
            raise TurnConflict("slot changed")
        self.data["slots"][room] = None

    def _answer(self, row):
        key = (row.session_id, row.request_id)
        if self.data["confirmations"][key].decision is not None:
            raise TurnConflict("already answered")
        self.data["confirmations"][key] = deepcopy(row)

    def _insert(self, collection, key, row):
        if key in self.data[collection]:
            raise RuntimeError("duplicate record")
        self.data[collection][key] = row

    def _lock(self, room):
        self.locks.append(room)
        return self.data["sessions"].get(room)

    def _assign(self, room, char, user):
        key = (room, char)
        self.data["controls"][key] = self.data["controls"][key].model_copy(update={"controller_user_id": user})

    def _release_all(self, room, user):
        for c in tuple(self.data["controls"].values()):
            if c.session_id == room and c.controller_user_id == user:
                self._assign(room, c.character_id, None)

    def _advance_version(self, room, expected_version):
        current = self.data["sessions"][room]
        if type(expected_version) is not int or current.state_version != expected_version:
            raise VersionConflict("room version changed")
        self.data["sessions"][room] = current.model_copy(update={"state_version": expected_version + 1})
        return expected_version + 1

    def _state(self, room, ns, entity, payload, *, expected_version=None):
        key = (room, ns, entity)
        current = self.data["states"].get(key)
        if expected_version is None and current is not None:
            raise RuntimeError("duplicate record")
        if expected_version is not None and (current is None or current.version != expected_version):
            raise VersionConflict("record version changed")
        row = StateRecord(session_id=room, namespace=ns, entity_id=entity,
                          version=0 if expected_version is None else expected_version + 1, payload=deepcopy(payload))
        self.data["states"][(room, ns, entity)] = row
        return row

    def commit(self):
        if self.rollback_only:
            raise RollbackOnlyError("transaction must roll back")
        self.database.data = deepcopy(self.data)

    def mark_rollback_only(self):
        self.rollback_only = True

    def __exit__(self, *args):
        self.database.active_works -= 1
        return False
