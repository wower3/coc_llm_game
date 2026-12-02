"""Dedicated, durable condition evaluation after approval and before atomic save."""
import json
from pathlib import Path
from uuid import uuid4
from copy import copy
from typing import Literal

from pydantic import ValidationError, model_serializer
from src_test.domain.game.contracts import RecordID, Version
from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable, DirectorProtocolError
from src_test.domain.game.runtime_budget import BudgetStart, RuntimeUsage, used
from src_test.domain.game.room_state import CharacterState
from src_test.domain.game.settlement import SettlementConflict, SettlementReviewDecision
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.session_copy import SceneConditionResult, PathSceneConditionResult
from src_test.service.memory_service import MemoryReader
from . import prompt_source
from .runtime_budget import RuntimeBudget


class SceneConditionUnavailable(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class ConditionWork(RuntimeUsage):
    budget_start: BudgetStart | None = None
    session_id: RecordID
    turn_id: RecordID
    request_hash: str
    basis_hash: str
    copy_hash: str
    profile: str
    decision: SettlementReviewDecision
    status: Literal["calling", "failed", "complete"]
    active_call_id: str | None = None
    expires_at: Version = 0
    result: SceneConditionResult | PathSceneConditionResult | None = None
    error_code: str | None = None

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        value = handler(self)
        if self.budget_start is None:
            value.pop("budget_start", None)
        return value


def work_id(turn_id):
    return "scene-condition-" + digest(turn_id)


def movement(context, proposal):
    row = next(r for r in context.states if r.namespace == "character" and r.entity_id == context.turn.character_id)
    origin = CharacterState.model_validate(row.payload).current.location_id
    destination = origin
    for step in proposal.steps:
        if step.kind == "move_character" and step.character_id == context.turn.character_id:
            destination = step.to_location_id
    return origin, destination


class SceneConditionAgent:
    def __init__(self, work_factory, model, *, runtime_budget=None, max_calls=3, max_input_chars=150000,
                 approval_profile=None, endpoint_only=True, snapshot_version=None):
        self.work_factory, self.model = work_factory, model
        self.runtime_budget = runtime_budget or RuntimeBudget()
        self.max_calls, self.max_input_chars = max_calls, max_input_chars
        self.endpoint_only = endpoint_only
        self.endpoint_approval_profile = approval_profile
        self.prompt = (Path(__file__).with_name("prompts") / "scene_condition_agent_v2.md").read_text(encoding="utf-8")
        self.legacy_prompt = (Path(__file__).with_name("prompts") / "scene_condition_agent.md").read_text(encoding="utf-8")
        self.path_prompt = (Path(__file__).with_name("prompts") / "scene_condition_agent_v3.md").read_text(encoding="utf-8")
        if prompt_source.using_snapshot(snapshot_version):
            # The three prompts are frozen per director version; the profiles are still derived,
            # because they fold in the reviewer profile of the room actually being played.
            frozen = prompt_source.condition(snapshot_version)
            self.prompt, self.legacy_prompt, self.path_prompt = (
                frozen.prompt, frozen.legacy_prompt, frozen.path_prompt)
        self.profile = self._profile_for_approval(approval_profile)
        self.legacy_profile = self._profile_for_approval(approval_profile,prompt=self.legacy_prompt)
        self.path_profile = self._profile_for_approval(approval_profile,prompt=self.path_prompt, result_schema=PathSceneConditionResult)
        self.execution = None

    def _profile_for_approval(self, approval_profile, *, prompt=None, result_schema=SceneConditionResult):
        return digest([self.prompt if prompt is None else prompt, result_schema.model_json_schema(), self.model.model,
                       self.model.configuration_hash, self.max_calls, self.max_input_chars, approval_profile])

    def for_approval_profile(self, approval_profile):
        bound = copy(self)
        # Old saved review21 retains the old route scope before conditions run.
        bound.endpoint_only = self.endpoint_only and approval_profile == self.endpoint_approval_profile
        bound.profile = self._profile_for_approval(approval_profile)
        bound.legacy_profile = self._profile_for_approval(approval_profile,prompt=self.legacy_prompt)
        bound.path_profile = self._profile_for_approval(approval_profile,prompt=self.path_prompt,result_schema=PathSceneConditionResult)
        return bound

    def bind(self, execution):
        bound = copy(self)
        bound.execution = execution
        return bound

    def _guard(self, work, context):
        session = work.sessions.lock(context.session_id)
        turn = work.turns.get(context.session_id, context.turn.turn_id)
        if (session is None or turn is None or session.state_version != context.progress.state_version
                or (turn.execution_id, turn.revision, turn.status) !=
                   (context.turn.execution_id, context.turn.revision, context.turn.status)):
            raise SettlementConflict("condition evaluation inputs are no longer current")
        reader = MemoryReader(work, session, turn_id=turn.turn_id)
        if reader.scene_copy is None or reader.scene_copy.content_hash != context.scene_copy.content_hash:
            raise SettlementConflict("game copy changed during condition evaluation")

    def approved(self, context):
        if context.scene_copy is None:
            return None
        with self.work_factory() as work:
            self._guard(work, context)
            row = work.states.get(context.session_id, "director", work_id(context.turn.turn_id))
            if row is None:
                return None
            record = ConditionWork.model_validate(row.payload)
            if (record.basis_hash, record.copy_hash) != (self.basis_hash(context), context.scene_copy.content_hash) or record.profile not in (self.profile,self.legacy_profile,self.path_profile):
                raise SceneConditionUnavailable("scene_condition_inputs_or_profile_changed")
            return record.decision.model_copy(update={"request_hash":context.request_hash})

    @staticmethod
    def basis_hash(context):
        # Worker lease/revision changes alone do not change the approved meaning.
        value=context.model_dump(mode="json")
        turn=value.pop("turn")
        value["turn_basis"]={key:turn[key] for key in ("session_id","turn_id","user_id","character_id","command")}
        return digest(value)

    @staticmethod
    def payload(context, proposal, *, path_conditions=False):
        origin, destination = movement(context, proposal)
        package = context.scene_copy.decomposition
        scene_ids = proposal.scene_path if path_conditions and proposal.scene_path else (origin, destination)
        selected = {key: package.scenes[key] for key in scene_ids}
        keys = tuple(dict.fromkeys(key for scene in selected.values() for key in scene.first))
        excerpts = {e.id:e.text for e in package.excerpts}
        materials = [{"id":key,"title":package.materials[key].title,
            "text":"\n\n".join(excerpts[ref] for ref in package.materials[key].refs),
            "source_refs":package.materials[key].refs,"map_text":package.materials[key].map_text} for key in keys]
        supplied = {ref for row in materials for ref in row["source_refs"]}
        # Include the original evidence actually used by this approved action,
        # even when it belongs to a shared material outside the two first packs.
        def source_ids(value):
            if isinstance(value,dict):
                if value.get("kind")=="source_excerpt" and value.get("id") in excerpts:
                    yield value["id"]
                for child in value.values():yield from source_ids(child)
            elif isinstance(value,list):
                for child in value:yield from source_ids(child)
        extra_refs=tuple(dict.fromkeys(ref for ref in source_ids(proposal.model_dump(mode="json")) if ref not in supplied))
        supplied.update(extra_refs)
        history = [row.payload["proposal"]["fact_summary"] for row in context.history
                   if row.payload.get("record_type") == "settlement_receipt" and row.payload.get("proposal",{}).get("fact_summary")][-8:]
        payload = {"origin":origin,"destination":destination,
            "scenes":{key:value.model_dump(mode="json") for key,value in selected.items()},
            "materials":materials,"additional_source_evidence":[{"id":ref,"text":excerpts[ref]} for ref in extra_refs],
            "approved_history":history,"current_states":[row.model_dump(mode="json") for row in context.states],
            "approved_facts":proposal.fact_summary,"approved_steps":[s.model_dump(mode="json") for s in proposal.steps],
            "actual_checks":[c.model_dump(mode="json") for c in context.checks]}
        if path_conditions and proposal.scene_path:
            payload["actual_scene_path"] = list(proposal.scene_path)
        return payload, supplied

    def needs_evaluation(self, origin, destination, proposal):
        return origin != destination or (not self.endpoint_only and len(proposal.scene_path) > 1)

    def evaluate(self, context, proposal, decision):
        origin, destination = movement(context, proposal)
        if not self.needs_evaluation(origin, destination, proposal):
            return None
        if decision.verdict != "approve" or decision.request_hash != context.request_hash:
            raise SettlementConflict("conditions require approval of this exact candidate")
        ttl = max(300, int(self.model.timeout_seconds) + 60)
        if self.execution is not None:
            self.execution.heartbeat(ttl_seconds=ttl)
        key, call_id = work_id(context.turn.turn_id), "condition-call-"+uuid4().hex
        with self.work_factory() as work:
            self._guard(work, context)
            row = work.states.get(context.session_id,"director",key,for_update=True)
            old = ConditionWork.model_validate(row.payload) if row else None
            if old is not None:
                if (old.basis_hash,old.copy_hash) != (self.basis_hash(context),context.scene_copy.content_hash) or old.profile not in (self.profile,self.legacy_profile,self.path_profile):
                    raise SceneConditionUnavailable("scene_condition_inputs_or_profile_changed")
                if old.status == "complete":
                    return old.result
                if old.status == "calling" and old.expires_at > work.jobs.now():
                    raise SceneConditionUnavailable("scene_condition_call_in_progress")
                if used(old,"reserved_calls") >= self.max_calls:
                    raise SceneConditionUnavailable("scene_condition_call_budget")
            profile = old.profile if old is not None else self.path_profile if proposal.scene_path and not self.endpoint_only else self.profile
            prompt = self.path_prompt if profile == self.path_profile else self.legacy_prompt if profile == self.legacy_profile else self.prompt
            result_schema = PathSceneConditionResult if profile == self.path_profile else SceneConditionResult
            payload, supplied = self.payload(context, proposal, path_conditions=profile == self.path_profile)
            messages = [{"role":"system","content":prompt+"\nJSON Schema:\n"+json.dumps(result_schema.model_json_schema(),ensure_ascii=False)},
                        {"role":"user","content":json.dumps(payload,ensure_ascii=False)}]
            chars = len(json.dumps(messages,ensure_ascii=False))
            if chars > self.max_input_chars:
                raise SceneConditionUnavailable("scene_condition_input_budget")
            record = ConditionWork(session_id=context.session_id,turn_id=context.turn.turn_id,
                request_hash=context.request_hash,copy_hash=context.scene_copy.content_hash,profile=profile,decision=decision,
                basis_hash=self.basis_hash(context),
                status="calling",active_call_id=call_id,expires_at=work.jobs.now()+ttl,
                reserved_calls=(old.reserved_calls if old else 0)+1,
                total_input_chars=(old.total_input_chars if old else 0)+chars)
            record = record.model_copy(update={"budget_start":old.budget_start if old else None})
            if not self.runtime_budget.allow_in(work,context.session_id,context.turn.turn_id,candidate_key=key,candidate=record,create=True):
                raise SceneConditionUnavailable("turn_budget_or_deadline")
            work.states.put(context.session_id,"director",key,record.model_dump(mode="json"),expected_version=row.version if row else None)
            work.commit()
        result, error = None, None
        try:
            reply = self.model.respond(messages,())
            if reply.tool_calls or not isinstance(reply.content,str) or len(reply.content) > 30000:
                raise ValueError("condition response must be bounded JSON without tools")
            result = result_schema.model_validate(json.loads(reply.content))
            if {e.scene_id for e in result.evaluations} != set(payload["scenes"]) or any(not set(e.source_refs) <= supplied for e in result.evaluations):
                raise ValueError("condition response used scenes or sources outside supplied input")
        except (ValueError,ValidationError,DirectorProtocolError):
            error = "scene_condition_output_invalid"
        except (DirectorModelError,DirectorModelUnavailable):
            error = "scene_condition_model_unavailable"
        if self.execution is not None:
            self.execution.heartbeat(ttl_seconds=ttl)
        with self.work_factory() as work:
            self._guard(work,context)
            row = work.states.get(context.session_id,"director",key,for_update=True)
            current = ConditionWork.model_validate(row.payload)
            if current.active_call_id != call_id:
                raise SettlementConflict("condition reply belongs to another call")
            saved = current.model_copy(update={"status":"failed" if error else "complete", "active_call_id":None,
                                               "error_code":error,"result":None if error else result})
            work.states.put(context.session_id,"director",key,saved.model_dump(mode="json"),expected_version=row.version)
            work.commit()
        if error:
            raise SceneConditionUnavailable(error)
        return result
