"""Room-owned combat: one published turn, one durable task, one authoritative state."""
from copy import deepcopy
from dataclasses import replace
from functools import cached_property
import logging
import time
from uuid import uuid4

from pydantic import ValidationError
from demos.combat.src import loading, runtime, weapons
from demos.combat.src.contracts import DemoError
from src_test.config.settings import load_settings
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.settlement import receipt_from_record
from src_test.domain.game.storage import VersionConflict
from src_test.domain.game.turns import RoomBusy
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from . import combat_loader
from .combat_handoff import KEY, current_combat
from .combat_store import RoomAgent, RoomStore, LEASE
from .combat_ending import RoomCombat
from .combat_return import public_records
from .feed_source import FeedSources
from .session_service import SessionService

log = logging.getLogger(__name__)


def _owner(work, room, character, actor, data):
    SessionService.require_actor(work, actor, room, character)
    if data and (data["character_id"] != character or data["user_id"] != actor.user_id):
        raise AccessDenied("combat belongs to another actor")


def _published(work, room, data):
    job = work.jobs.for_turn(room, data["turn_id"], "publication")
    return job and job.status == "succeeded"


def _reply(work, room, data):
    receipt = receipt_from_record(work.events.get(room, data["receipt_id"]))
    if not receipt or not receipt.proposal.combat or any(getattr(receipt, k) != data[k] for k in
            ("turn_id","proposal_hash","bundle_hash","character_id","user_id","state_version","release_id")):
        raise VersionConflict("combat approval changed")
    job = work.jobs.for_turn(room, data["turn_id"], "publication")
    feed = FeedSources(work, room)
    parts = []
    for key, value in sorted(job.input_refs.items()):
        if key.startswith("message_"):
            item = work.outbox.get(room, value)
            if item and data["user_id"] in item.audience:
                source = feed.resolve(item, data["user_id"])
                if data["character_id"] in source.characters and source.payload.turn_id == data["turn_id"]:
                    parts.append(source.payload.text)
    if len(parts) != 1:
        raise VersionConflict("no unique published combat entrance")
    return parts[0]


class CombatService:
    def __init__(self, factory, *, settings=None, loader=None, director=None, reviewer=None, catalogue=None):
        self.factory = factory
        self.settings = settings or load_settings().director
        self.loader = loader
        self.director = director
        self.reviewer = reviewer or CompatibleDirectorModel(replace(self.settings, json_mode=True,
            timeout_seconds=runtime.TIMEOUT_SECONDS))
        self._catalogue = catalogue

    @cached_property
    def catalogue(self):
        return self._catalogue or weapons.mysql_catalogue()

    def _engine(self, store):
        agent = RoomAgent(store, settings=self.settings, model=self.director, catalogue=self.catalogue)
        return RoomCombat(store, agent=agent, reviewer=self.reviewer)

    def view(self, actor, room, character):
        with self.factory() as work:
            row = current_combat(work, room)
            data = row and row.payload
            returned = data and data["status"] == "returned"
            _owner(work, room, character, actor, None if returned else data)
            records = public_records(work,room,actor.user_id,character) if data else []
            head = {"records":records} if records else {}
            if not data or returned or not _published(work, room, data):
                return dict(head,status="none")
            head.update(id=data["id"], turn_id=data["turn_id"], version=data["version"])
            if data.get("lease") and data["until"] > time.time():
                return dict(head, status="busy")
            if "state" not in data:
                return dict(head, status="pending" if data["status"]=="pending" else "paused")
        store = RoomStore(self.factory, room, data["id"])
        view = self._engine(store).public(data["id"], data["version"], deepcopy(data["state"]))
        # The host has already sent the first keeper message through the approved feed.
        view["history"] = view["history"][1:]
        if view["paused"]:
            view["pause_reason"] = "本次战斗处理已暂停，可以继续处理。"
        return dict(head, status="ended" if view["ended"] else "active", combat=view)

    def _claim(self, actor, room, character, combat_id, *, loading_only):
        with self.factory() as work:
            session = work.sessions.lock(room)
            row = current_combat(work, room, lock=True)
            data = row and deepcopy(row.payload)
            _owner(work, room, character, actor, data)
            if data and data["id"] == combat_id and data["status"] == "returned":
                return None
            if not data or combat_id != data["id"] or session.state_version != data["state_version"]:
                raise VersionConflict("stale combat")
            if not _published(work, room, data):
                raise RoomBusy("waiting for publication")
            if data.get("lease") and data["until"] > time.time():
                raise RoomBusy("combat is being processed")
            if loading_only == ("state" in data):
                if loading_only:
                    return None
                raise RoomBusy("combat is not ready")
            if loading_only:
                data.update(reply=_reply(work, room, data), status="loading")
            token = uuid4().hex
            data.update(lease=token, until=time.time()+LEASE)
            work.states.put(room, "director", KEY, data, expected_version=row.version)
            work.commit()
        return RoomStore(self.factory, room, combat_id, token)

    @staticmethod
    def _release(store):
        if store.closed:
            return
        with store.edit() as (_, data):
            data.pop("lease", None)
            data.pop("until", None)
            if "state" not in data:
                data["status"] = "paused"

    def _prepare(self, store):
        request = store.read()
        combat = self._engine(store)
        story = combat_loader.packet(request, self.catalogue)
        messages = combat_loader.messages(story, self.catalogue)
        model = self.loader or CompatibleDirectorModel(replace(self.settings, json_mode=True,
            timeout_seconds=runtime.TIMEOUT_SECONDS))
        if not self.loader and not self.settings.api_key:
            raise DemoError("缺少模型配置。", 503)
        if request.get("feedback"):
            messages.append({"role":"user","content":request["feedback"]})
        for attempt in range(3):
            with store.edit() as (_, data):
                data["attempts"] += 1
            answer = model.respond(messages, ())
            try:
                if answer.tool_calls:
                    raise DemoError("只输出配置 JSON。", 422)
                plan = combat_loader.Plan.model_validate_json(answer.content)
                state, mapping = combat_loader.build(combat.engine, request, story, plan)
                break
            except (ValidationError, DemoError) as exc:
                if isinstance(exc, DemoError):
                    if exc.status >= 500:
                        raise
                    reason = exc.message
                else:
                    reason = str([(e["loc"],e["type"]) for e in exc.errors()][:8])
                feedback = "配置未生效，核对并重新输出完整 JSON。"+reason[:600]
                messages.extend([{"role":"assistant", "content":answer.content or ""},
                                 {"role":"user","content":feedback}])
                with store.edit() as (_, data):
                    data["feedback"] = feedback
        else:
            raise DemoError("战斗初始化需要重试。", 422)
        state["profile"] = combat.agent.profile
        sid = request["id"]
        if combat.engine.decision(state)["controller"] != "player":
            # Reuse the Demo's transition into the first NPC or surprise decision.
            loading.ready(combat, sid, {"work":{"receipt_ids":[]},
                "loading":{"player_message":request["message"]}}, state, 0)
        with store.edit() as (_, data):
            data.update(state=state, bindings=mapping, status="active", version=1)
            for key in ("feedback","context","people","message","reply"):
                data.pop(key,None)
        if state["work"]:
            combat._run(sid, 1, state)

    def start_published(self, room):
        from src_test.domain.game.access import Principal
        with self.factory() as work:
            row = current_combat(work, room)
            if not row or row.payload["status"] != "pending" or not _published(work, room, row.payload):
                return
            data = row.payload
        try:
            self.prepare(Principal(user_id=data["user_id"]), room, data["character_id"], data["id"])
        except RoomBusy:
            pass  # The connected room page won the same claim.

    def prepare(self, actor, room, character, combat_id):
        store = self._claim(actor, room, character, combat_id, loading_only=True)
        if store:
            try:
                self._prepare(store)
            except VersionConflict:
                raise
            except Exception as exc:
                log.warning("Combat preparation paused (%s)", type(exc).__name__)
            finally:
                self._release(store)
        return self.view(actor, room, character)

    def submit(self, actor, room, character, combat_id, command):
        store = self._claim(actor, room, character, combat_id, loading_only=False)
        if store is None:
            if not RoomStore(self.factory,room,combat_id).receipt(combat_id,command):
                raise DemoError("本场战斗已结束，请重新读取。",409)
            return self.view(actor,room,character)
        try:
            self._engine(store).submit(combat_id, command)
        finally:
            self._release(store)
        return self.view(actor, room, character)
