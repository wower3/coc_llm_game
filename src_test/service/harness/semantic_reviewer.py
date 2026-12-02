"""Persisted read-only semantic review, fenced by the active Director execution."""

import json
from src_test.domain.game.runtime_budget import used
import math
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from src_test.domain.game.context import ContextError
from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable, DirectorProtocolError
from src_test.domain.game.review import (
    ReviewBusy,ReviewConflict,ReviewContinuation,ReviewEvaluation,ReviewFeedback,ReviewLimits,ReviewProfile,ReviewTrace,
    ReviewUnavailable,ReviewWork,SemanticReviewResult,VERIFIED_RULE_PROFILE,
)
from src_test.domain.game.settlement import SettlementReviewDecision
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobService
from . import prompt_source
from .context_manager import ContextManager
from .director_exposure import Exposure
from .director_runner import encoded
from .review_context import proposal_source_refs, review_messages
from .model_messages import assistant_message, validated_reply
from .tool_feedback import invalid_arguments, read_rejection, place_execution_budget
from .investigator_context import invoke_model_read, scoped_record_tools
from .compact_input import compact_view
from .material_view import read_material
from .review_items import (
    REVIEW_DECISION_REPLY, SINGLE_FEEDBACK_REPLY, ReviewItemsError, decode_review_items, decode_review_note,
    review_item_schema, revision_issues,
)
from .review_packet import evidence_packet, proposal_evidence


def review_work_id(turn_id):return "semantic-review-"+digest(turn_id)
def change(record,**values):return ReviewWork.model_validate({**record.model_dump(),**values})
def stop(record,status,code):return change(record,status=status,error_code=code,attempt_id=None,active_call_id=None)


def candidate_number(record, proposal):
    """A new submitted proposal advances the label; transport/format retries do not."""
    hashes = tuple(dict.fromkeys(result.proposal_hash for result in record.results))
    return hashes.index(proposal.content_hash)+1 if proposal.content_hash in hashes else len(hashes)+1


class SemanticReviewer:
    def __init__(self,work_factory,model,*,limits=None,contexts=None,runtime_budget=None,semantic_view=False,
                 semantic_version=4, protect_actor_data=False, contract_guidance=False, snapshot_version=None):
        from .runtime_budget import RuntimeBudget
        self.runtime_budget=runtime_budget or RuntimeBudget()
        self.work_factory,self.model=work_factory,model
        self.limits=limits or ReviewLimits()
        self.contexts=contexts or ContextManager(work_factory)
        self.tools=self.contexts.tool_specs()
        allowed={t["name"] for t in ContextManager.tool_specs()}
        if any(t["name"] not in allowed for t in self.tools):
            raise ValueError("semantic review requires the base read-only tool scope")
        self.prompt=(Path(__file__).with_name("prompts")/"semantic_review_v3.md").read_text(encoding="utf-8")
        self.prompt+="\n"+(Path(__file__).with_name("prompts")/"knowledge_projection.md").read_text(encoding="utf-8")
        self.profile=ReviewProfile(model=model.model,configuration_hash=model.configuration_hash,
            prompt_hash=digest(self.prompt),tools_hash=digest(self.tools),schema_hash=digest(SemanticReviewResult.model_json_schema()),
            rule_profile_hash=digest(VERIFIED_RULE_PROFILE),limits=self.limits)
        self.semantic_view = semantic_view
        self.semantic_version = semantic_version if semantic_view else 0
        self.contract_guidance = contract_guidance
        # Director version that produced this reviewer payload; only the snapshot source needs it,
        # because reviewer versions are derived and a few of them are shared between directories.
        self.snapshot_version = snapshot_version
        self.pre_contract_guidance_profile = None
        self.protect_actor_data = protect_actor_data or self.semantic_version >= 3
        self.previous_profile = None
        self.previous_semantic_profile = None
        self.pre_actor_profile = None
        self.pre_compact_profile = None
        self.pre_items_profile = None
        self.pre_roll_profile = None
        self.pre_evidence_profile = None
        self.pre_packet_profile = None
        self.pre_grouped_profile = None
        self.pre_compact_settlement_profile = None
        self.pre_shared_evidence_profile = None
        self.pre_single_feedback_profile = None
        self.pre_approval_summary_profile = None
        self.pre_agent_push_profile = None
        self.pre_scene_consistency_profile = None
        self.pre_cross_scene_profile = None
        self.pre_scene_mode_profile = None
        self.pre_plain_labels_profile = None
        self.pre_numbered_labels_profile = None
        self.pre_free_play_profile = None
        self.pre_routes_profile = None
        self.pre_user_routes_profile = None
        self.fact_summary_prompt = None
        self.schema = SemanticReviewResult.model_json_schema()
        # Same two-switch trick as the Director: `semantic_view` covers the first half, while the
        # version-gated tail sits at function level, and `contract_guidance` does not consult a
        # version at all. Park them for the length of the ladder, restore right before the TTL.
        if semantic_view and prompt_source.using_snapshot():
            self._from_snapshot()
            self._frozen_version = self.semantic_version
            self.semantic_version = 0
            contract_guidance = False
            semantic_view = False
        if semantic_view:
            self.previous_profile = self.profile
            self.prompt = (Path(__file__).with_name("prompts") / "review_semantic.md").read_text(encoding="utf-8")
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-semantic-1", "prompt": self.prompt}),
            })
            if self.semantic_version >= 2:
                self.previous_semantic_profile = self.profile
                guidance = Path(__file__).with_name("prompts") / "semantic_input.md"
                self.prompt += "\n" + guidance.read_text(encoding="utf-8")
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-semantic-2", "prompt": self.prompt}),
                })
            if self.semantic_version >= 3:
                self.pre_actor_profile = self.profile
                guidance = Path(__file__).with_name("prompts") / "investigator_input.md"
                self.prompt += "\n" + guidance.read_text(encoding="utf-8")
                self.tools = scoped_record_tools(self.tools)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-semantic-3", "prompt": self.prompt}),
                    "tools_hash": digest(self.tools),
                })
            if self.semantic_version >= 4:
                self.pre_compact_profile = self.profile
                guidance = Path(__file__).with_name("prompts") / "compact_input.md"
                self.prompt += "\n" + guidance.read_text(encoding="utf-8")
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-semantic-4", "prompt": self.prompt}),
                })
            if self.semantic_version >= 5:
                self.pre_items_profile = self.profile
                self.prompt = (Path(__file__).with_name("prompts") / "review_items.md").read_text(encoding="utf-8")
                self.schema = review_item_schema()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-items-5", "prompt": self.prompt}),
                    "schema_hash": digest(self.schema),
                })
            if self.semantic_version >= 6:
                self.pre_roll_profile = self.profile
                self.prompt += "\n\n核对骰子披露。暗骰的执行、骰点、是否通过和成功等级只供主持，玩家正文只写该剧本条目允许角色感知的内容或 NPC 表现。明骰数值已由程序显示，候选不得给出不同骰点或将取消写成失败。"
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-rolls-6", "prompt": self.prompt}),
                })
            if self.semantic_version >= 7:
                self.pre_evidence_profile = self.profile
                self.prompt += ("\n\n先逐项对照候选、玩家原话和首包证据。栏目「本轮已执行的检定（可直接引用）」"
                                "由程序提供，方括号内 ID 可直接写入 evidence。"
                                "核对同意或取消看当前状态，核对骰点与成败看该栏目。"
                                "仅当缺少会改变审阅结论的具体事实时查询，例如需核对正文新声称的场景细节。")
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-initial-evidence-7", "prompt": self.prompt}),
                })
            if self.semantic_version >= 8:
                self.pre_packet_profile = self.profile
                self.prompt = (Path(__file__).with_name("prompts") / "review_evidence.md").read_text(encoding="utf-8")
                self.tools = ()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-evidence-packet-8", "prompt": self.prompt}),
                    "tools_hash": digest(self.tools),
                })
            if self.semantic_version >= 9:
                self.pre_grouped_profile = self.profile
                self.prompt = (Path(__file__).with_name("prompts") / "review_grouped_proposal.md").read_text(encoding="utf-8")
                self.schema = review_item_schema(grouped=True)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-grouped-9", "prompt": self.prompt}),
                    "schema_hash": digest(self.schema),
                })
            if self.semantic_version >= 10:
                self.pre_compact_settlement_profile = self.profile
                self.prompt += "\n\n" + (Path(__file__).with_name("prompts") / "review_settlement.md").read_text(
                    encoding="utf-8").strip()
                self.schema = review_item_schema(grouped=True, compact=True)
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-settlement-10", "prompt": self.prompt}),
                    "schema_hash": digest(self.schema),
                })
            if self.semantic_version >= 11:
                self.pre_shared_evidence_profile = self.profile
                prompts = Path(__file__).with_name("prompts")
                self.prompt = "\n\n".join((prompts / name).read_text(encoding="utf-8").strip()
                    for name in ("review_grouped_proposal.md", "review_shared_evidence.md"))
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-shared-evidence-11", "prompt": self.prompt}),
                })
            if self.semantic_version >= 12:
                self.pre_single_feedback_profile = self.profile
                self.prompt = (Path(__file__).with_name("prompts") / "review_single_feedback.md").read_text(
                    encoding="utf-8").strip()
                self.schema = SINGLE_FEEDBACK_REPLY.json_schema()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-single-feedback-12", "prompt": self.prompt}),
                    "schema_hash": digest(self.schema),
                })
            if self.semantic_version >= 13:
                self.pre_approval_summary_profile = self.profile
                self.prompt = (Path(__file__).with_name("prompts") / "review_decision_only.md").read_text(
                    encoding="utf-8").strip()
                self.schema = REVIEW_DECISION_REPLY.json_schema()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-approval-summary-13", "prompt": self.prompt}),
                    "schema_hash": digest(self.schema),
                })
            if self.semantic_version >= 14:
                self.pre_agent_push_profile = self.profile
                self.prompt += "\n\n" + (Path(__file__).with_name("prompts") / "review_agent_push.md").read_text(
                    encoding="utf-8").strip()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-agent-push-14", "prompt": self.prompt}),
                })
            if self.semantic_version >= 15:
                self.pre_scene_consistency_profile = self.profile
                self.prompt += "\n\n" + (Path(__file__).with_name("prompts") / "review_scene_consistency.md").read_text(
                    encoding="utf-8").strip()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-scene-consistency-15", "prompt": self.prompt}),
                })
            if self.semantic_version >= 16:
                self.pre_cross_scene_profile = self.profile
                self.prompt += "\n\n" + (Path(__file__).with_name("prompts") / "review_cross_scene.md").read_text(
                    encoding="utf-8").strip()
                self.profile = self.profile.model_copy(update={
                    "prompt_hash": digest({"view": "review-cross-scene-16", "prompt": self.prompt}),
                })
        if self.semantic_version >= 17:
            self.pre_scene_mode_profile = self.profile
            prompts = Path(__file__).with_name("prompts")
            self.prompt = "\n\n".join((prompts/name).read_text(encoding="utf-8").strip() for name in
                ("review_scene.md", "review_agent_push.md", "review_scene_input.md"))
            self.profile = self.profile.model_copy(update={"prompt_hash":digest([self.prompt,"scene-review-17"])})
        if self.semantic_version >= 18:
            self.pre_plain_labels_profile = self.profile
            prompts = Path(__file__).with_name("prompts")
            self.prompt = "\n\n".join((prompts/name).read_text(encoding="utf-8").strip() for name in
                ("review_scene_fp.md", "review_agent_push_fp.md", "review_scene_input_fp.md"))
            self.fact_summary_prompt = (prompts/"review_fact_summary_fp.md").read_text(encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={"prompt_hash":digest([
                self.prompt, self.fact_summary_prompt, "scene-review-fp-18"])})
        if self.semantic_version >= 19:
            self.pre_numbered_labels_profile = self.profile
            prompts = Path(__file__).with_name("prompts")
            self.prompt = "\n\n".join((prompts/name).read_text(encoding="utf-8").strip() for name in
                ("review_scene_numbered.md", "review_agent_push_fp.md", "review_scene_input_fp.md"))
            self.profile = self.profile.model_copy(update={"prompt_hash":digest([
                self.prompt, self.fact_summary_prompt, "scene-review-numbered-19"])})
        if self.semantic_version >= 20:
            self.pre_free_play_profile = self.profile
            self.prompt = "\n\n".join((prompts/name).read_text(encoding="utf-8").strip() for name in
                ("review_scene_free_play.md", "review_agent_push_fp.md", "review_scene_input_fp.md"))
            self.profile = self.profile.model_copy(update={"prompt_hash":digest([
                self.prompt, self.fact_summary_prompt, "scene-review-free-play-20"])})
        if self.semantic_version >= 21:
            self.pre_routes_profile = self.profile
            route_base_prompt = self.prompt
            self.prompt += "\n\n" + (prompts / "review_scene_routes.md").read_text(encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={"prompt_hash": digest([
                self.prompt, self.fact_summary_prompt, "scene-review-routes-21"])})
        if self.semantic_version >= 22:
            self.pre_user_routes_profile = self.profile
            self.prompt = route_base_prompt + "\n\n" + (prompts / "review_scene_routes_user.md").read_text(encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={"prompt_hash": digest([
                self.prompt, self.fact_summary_prompt, "scene-review-user-routes-22"])})
        if contract_guidance:
            self.pre_contract_guidance_profile = self.profile
            self.prompt += "\n只读参数错误应按公开字段路径修正；当前读取范围或版本拒绝不是参数格式错误，也不代表新剧情事实。"
            self.profile = self.profile.model_copy(update={"prompt_hash":digest([self.profile.prompt_hash,self.prompt,"read-tool-feedback-2"])})
        if getattr(self, "_frozen_version", None) is not None:
            self.semantic_version = self._frozen_version
            del self._frozen_version
        self.ttl_seconds=max(300,math.ceil(model.timeout_seconds)+60)
        if self.ttl_seconds>3600:raise ValueError("review timeout leaves no bounded lease margin")

    def _from_snapshot(self):
        """Take the reviewer's prompt, tools and identity from the frozen directory.

        `fact_summary_prompt` is a separate input, not a slice of `prompt`, so it is read on its
        own; leaving it live would let a frozen version feed current text to the model.
        """
        frozen = prompt_source.review(self.semantic_version, self.snapshot_version)
        self.prompt = frozen.prompt
        self.tools = frozen.tools
        self.schema = frozen.schema
        self.fact_summary_prompt = frozen.fact_summary
        self.profile = ReviewProfile(model=self.model.model, configuration_hash=frozen.configuration_hash,
            prompt_hash=frozen.identity["prompt_hash"], tools_hash=frozen.identity["tools_hash"],
            schema_hash=frozen.schema_hash, rule_profile_hash=digest(VERIFIED_RULE_PROFILE), limits=self.limits)

    def bind(self,execution,*,retry_failed=False):return BoundReviewer(self,execution,retry_failed=retry_failed)

    def accepts_profile(self, profile):
        return profile in (self.profile, self.previous_profile, self.previous_semantic_profile,
                           self.pre_actor_profile, self.pre_compact_profile, self.pre_items_profile,
                           self.pre_roll_profile, self.pre_evidence_profile, self.pre_packet_profile,
                           self.pre_grouped_profile, self.pre_compact_settlement_profile, self.pre_shared_evidence_profile,
                           self.pre_single_feedback_profile, self.pre_approval_summary_profile, self.pre_agent_push_profile,
                           self.pre_scene_consistency_profile, self.pre_cross_scene_profile, self.pre_contract_guidance_profile,
                           self.pre_scene_mode_profile, self.pre_plain_labels_profile, self.pre_numbered_labels_profile,
                           self.pre_free_play_profile, self.pre_routes_profile, self.pre_user_routes_profile)

    def candidate_label_mode(self, profile):
        if profile == self.profile:
            return "numbered" if self.semantic_version >= 19 else "plain" if self.semantic_version >= 18 else None
        if profile == self.pre_numbered_labels_profile:
            return "plain"
        if profile in (self.pre_free_play_profile, self.pre_routes_profile, self.pre_user_routes_profile):
            return "numbered"
        return None

    def _guard(self,work,execution,context,proposal):
        job,turn=JobService._current(work,execution.claim)
        session=work.sessions.lock(job.session_id)
        binding=work.session_bindings.get(job.session_id)
        if (job.kind!="director" or turn!=context.turn or turn.session_id!=context.session_id
                or binding is None or (binding.release_id,binding.bundle_hash)!=(context.release_id,context.bundle_hash)
                or session.state_version!=context.progress.state_version or session.state_version!=proposal.expected_state_version
                or context.proposal_hash!=proposal.content_hash or work.checks.for_turn(turn.session_id,turn.turn_id)!=context.checks):
            raise ReviewConflict("review inputs or execution changed")
        return turn

    def _start(self,execution,context,proposal,retry_failed):
        with self.work_factory() as work:
            turn=self._guard(work,execution,context,proposal)
            row=work.states.get(turn.session_id,"director",review_work_id(turn.turn_id),for_update=True)
            if row:
                record=ReviewWork.model_validate(row.payload)
                if (record.session_id,record.turn_id,record.base_state_version,record.bundle_hash)!=(
                        turn.session_id,turn.turn_id,proposal.expected_state_version,context.bundle_hash):
                    raise ReviewConflict("stored review has another profile or binding")
                if record.profile != self.profile:
                    if self.accepts_profile(record.profile):
                        return record, None
                    raise ReviewConflict("stored review has another profile or binding")
                cached=next((r for r in record.results if r.request_hash==context.request_hash),None)
                if cached:return record,cached
                if record.status=="exhausted" or record.status=="failed" and not retry_failed:
                    raise ReviewUnavailable(record.error_code or "review_failed")
                if record.status in ("running","calling") and record.execution_id==turn.execution_id:
                    raise ReviewBusy("another handler owns this review")
                if used(record,"request_count")>=self.limits.max_requests:
                    record=stop(record,"exhausted","review_request_budget")
                else:
                    trace=record.trace
                    if record.status in ("running","calling"):
                        trace=(*trace,ReviewTrace(kind="interrupted",digest=digest(record.active_call_id),code="previous_execution_lost"))
                    record=change(record,status="running",execution_id=turn.execution_id,attempt_id="review-attempt-"+uuid4().hex,
                        active_call_id=None,request_hash=context.request_hash,request_count=record.request_count+1,
                        format_revisions=0,error_code=None,trace=trace)
            else:
                record=ReviewWork(session_id=turn.session_id,turn_id=turn.turn_id,
                    base_state_version=proposal.expected_state_version,bundle_hash=context.bundle_hash,profile=self.profile,
                    status="running",execution_id=turn.execution_id,attempt_id="review-attempt-"+uuid4().hex,
                    request_hash=context.request_hash,request_count=1)
            work.states.put(turn.session_id,"director",review_work_id(turn.turn_id),record.model_dump(mode="json"),
                expected_version=row.version if row else None)
            work.commit()
            if record.status=="exhausted":raise ReviewUnavailable(record.error_code)
            return record,None

    def _update(self,execution,context,proposal,attempt,transform):
        with self.work_factory() as work:
            turn=self._guard(work,execution,context,proposal)
            row=work.states.get(turn.session_id,"director",review_work_id(turn.turn_id),for_update=True)
            if row is None:raise ReviewConflict("review work missing")
            record=ReviewWork.model_validate(row.payload)
            if record.execution_id!=turn.execution_id or record.attempt_id!=attempt or record.request_hash!=context.request_hash:
                raise ReviewConflict("review attempt no longer owns its result")
            result=transform(record)
            from .runtime_budget import increased
            denied=increased(record,result) and not self.runtime_budget.allow_in(work,turn.session_id,turn.turn_id,
                candidate_key=review_work_id(turn.turn_id),candidate=result,create=True)
            if denied:result=stop(record,"exhausted","turn_budget_or_deadline")
            work.states.put(turn.session_id,"director",row.entity_id,result.model_dump(mode="json"),expected_version=row.version)
            work.commit()
            if denied:raise ReviewUnavailable("turn_budget_or_deadline")
            return result

    def _reserve(self,execution,context,proposal,attempt,messages):
        count=len(encoded(messages))+len(encoded(self.tools))
        def reserve(r):
            if (used(r,"reserved_calls")>=self.limits.max_model_calls or count>self.limits.max_input_chars
                    or used(r,"total_input_chars")+count>self.limits.max_total_input_chars):
                return stop(r,"exhausted","review_model_or_input_budget")
            if r.status!="running":raise ReviewBusy("review call still outstanding")
            call_id="review-call-"+uuid4().hex
            return change(r,status="calling",active_call_id=call_id,reserved_calls=r.reserved_calls+1,
                total_input_chars=r.total_input_chars+count,trace=(*r.trace,
                    ReviewTrace(kind="model_reserved",digest=digest(messages),code=call_id)))
        return self._update(execution,context,proposal,attempt,reserve)

    def _repair(self,execution,context,proposal,attempt,paths):
        def repair(r):
            if r.format_revisions>=self.limits.max_format_revisions:return stop(r,"exhausted","review_format_budget")
            return change(r,format_revisions=r.format_revisions+1,trace=(*r.trace,
                ReviewTrace(kind="validation",digest=digest(paths),code="review_output_requires_revision")))
        return self._update(execution,context,proposal,attempt,repair)

    @staticmethod
    def _paths(result,exposure,proposal,*,allow_context_only=False,require_approval_evidence=True):
        paths=[]
        evidence=[*result.evidence,*(e for i in result.issues for e in i.evidence)]
        for ref in evidence:
            key={"source_excerpt":"source_excerpt_ids","game_event":"event_ids","check_result":"check_ids"}[ref.kind]
            if ref.id not in exposure.values[key]:paths.append("review.evidence.not_provided")
        for issue in result.issues:
            node=proposal.model_dump(mode="json")
            for part in issue.target_path:
                if isinstance(node,dict) and part in node:node=node[part]
                elif isinstance(node,list) and part.isdigit() and int(part)<len(node):node=node[int(part)]
                else:
                    paths.append("review.issue.target_path_unavailable")
                    break
        context_only = (allow_context_only and not proposal.steps and not proposal.check_ids
                        and all(row.context_basis == "current_turn" for row in proposal.disclosures))
        if (require_approval_evidence and result.verdict=="approve" and (proposal.steps or proposal.disclosures or proposal.check_ids)
                and not result.evidence and not context_only):
            paths.append("review.approval.requires_grounding")
        return tuple(dict.fromkeys(paths))

    def _cited_checks(self, execution, context, proposal):
        current = {row.check_id for row in context.checks}
        refs = {ref.id for ref in proposal_evidence(proposal) if ref.kind == "check_result"} - current
        if not refs:
            return ()
        with self.work_factory() as work:
            turn = self._guard(work, execution, context, proposal)
            rows = tuple(work.checks.get(turn.session_id, ref) for ref in sorted(refs))
            if any(row is None or row.applied_state_version is None for row in rows):
                raise ReviewConflict("cited prior check is not settled room evidence")
            return rows

    def review(self,execution,context,proposal,*,retry_failed=False):
        from .semantic_view import director_view, query_view, semantic_query_view
        options = {"include_investigator_conditions": True} if self.semantic_version >= 3 else {}
        if self.semantic_version >= 4:
            options["include_critical_events"] = True
        if self.semantic_version >= 14:
            options["include_turn_summaries"] = True
        if self.semantic_version >= 15:
            options["include_scene_connections"] = True
        source_refs = proposal_source_refs(context, proposal)
        frame=self.contexts.build(execution.claim,preferred_source_refs=source_refs,
            include_current_event_sources=True, **options)
        record,cached=self._start(execution,context,proposal,retry_failed)
        if record.profile != self.profile:
            if self.contract_guidance and record.profile == self.pre_contract_guidance_profile:
                previous = SemanticReviewer(self.work_factory,self.model,limits=self.limits,contexts=self.contexts,
                    runtime_budget=self.runtime_budget,semantic_view=self.semantic_view,semantic_version=self.semantic_version,
                    protect_actor_data=self.protect_actor_data)
                return previous.review(execution,context,proposal,retry_failed=retry_failed)
            previous_version = {self.previous_semantic_profile: 1, self.pre_actor_profile: 2,
                                self.pre_compact_profile: 3, self.pre_items_profile: 4,
                                self.pre_roll_profile: 5, self.pre_evidence_profile: 6,
                                self.pre_packet_profile: 7, self.pre_grouped_profile: 8,
                                self.pre_compact_settlement_profile: 9, self.pre_shared_evidence_profile: 10,
                                self.pre_single_feedback_profile: 11, self.pre_approval_summary_profile: 12,
                                self.pre_agent_push_profile: 13, self.pre_scene_consistency_profile: 14,
                                self.pre_cross_scene_profile: 15, self.pre_scene_mode_profile: 16,
                                self.pre_plain_labels_profile: 17, self.pre_numbered_labels_profile: 18,
                                self.pre_free_play_profile: 19, self.pre_routes_profile: 20,
                                self.pre_user_routes_profile: 21}.get(record.profile, 0)
            previous = SemanticReviewer(self.work_factory, self.model, limits=self.limits,
                                        contexts=self.contexts, runtime_budget=self.runtime_budget,
                                        semantic_view=bool(previous_version), semantic_version=previous_version,
                                        protect_actor_data=self.protect_actor_data)
            return previous.review(execution, context, proposal, retry_failed=retry_failed)
        if cached:return cached
        attempt=record.attempt_id
        visible = director_view(frame, review=True) if self.semantic_view else None
        aliases = None
        grouped = self.semantic_version >= 9
        compact = self.semantic_version >= 10
        single_feedback = self.semantic_version >= 12
        approval_summary_only = self.semantic_version >= 13
        snapshot_hash = None
        prior = None
        if grouped:
            snapshot_hash = digest([context.progress.model_dump(mode="json"),
                context.turn.command.model_dump(mode="json"),
                frame.data["runtime_confirmed"]["confirmed_input_choices"],
                [row.model_dump(mode="json") for row in context.checks]])
            saved = record.continuation
            if saved and saved.snapshot_hash == snapshot_hash and saved.review_id in record.applied_feedback_ids:
                prior = saved
        if self.semantic_version >= 8:
            checks = self._cited_checks(execution, context, proposal)
            messages, exposure, aliases, supplied, labels = evidence_packet(frame, visible, context, proposal, checks,
                self.prompt, self.schema, grouped=grouped, compact=compact, shared=self.semantic_version >= 11,
                prior=prior, version=candidate_number(record,proposal) if self.semantic_version >= 19 else record.request_count,
                max_chars=self.limits.max_input_chars, semantic_push=self.semantic_version >= 14,
                scene_consistency=self.semantic_version >= 15, plain_labels=self.semantic_version >= 18,
                fact_summary_prompt=self.fact_summary_prompt, versioned_labels=self.semantic_version >= 19)
            packet = tuple(messages)
        else:
            if self.semantic_version >= 4:
                event_refs = {step.value.definition_id for step in proposal.steps if step.kind == "record_occurrence"}
                visible = compact_view(visible, review_events=event_refs, review_sources=source_refs)
            messages=review_messages(frame,context,proposal,self.prompt,self.schema,visible=visible,
                                     semantic_version=self.semantic_version, protect_actor_data=self.protect_actor_data)
            exposure=Exposure();exposure.initial(frame, visible=visible)
            for check in context.checks:exposure.add("check_ids",check.check_id)
        mounted = {tool["name"] for tool in self.tools}
        seen=set()
        budget_position=None
        while True:
            execution.heartbeat(ttl_seconds=self.ttl_seconds,checkpoint_refs={"semantic_review_work_id":review_work_id(record.turn_id)})
            if not self.semantic_view:
                budget_position=place_execution_budget(messages,record,self.limits,budget_position)
            record=self._reserve(execution,context,proposal,attempt,messages)
            if record.status=="exhausted":raise ReviewUnavailable(record.error_code)
            call_id=record.active_call_id
            reply=None;invalid=False;protocol_code="invalid_protocol"
            try:
                reply=self.model.respond(messages,self.tools)
                reply=validated_reply(reply)
                if len(encoded(reply.model_dump(mode="json")))>self.limits.max_output_chars:
                    raise DirectorProtocolError("review response too large")
            except (DirectorModelError,DirectorModelUnavailable) as error:
                code=error.code if isinstance(error,DirectorModelError) else "review_model_unavailable"
                self._update(execution,context,proposal,attempt,lambda r:stop(r,"failed",code))
                raise ReviewUnavailable(code) from None
            except (DirectorProtocolError,ValidationError) as error:
                invalid = True
                if isinstance(error, DirectorProtocolError) and error.diagnostics:
                    protocol_code = error.trace_code
            execution.heartbeat(ttl_seconds=self.ttl_seconds)
            def save_reply(r):
                if r.active_call_id!=call_id:raise ReviewConflict("review reply has another call binding")
                return change(r,status="running",active_call_id=None,trace=(*r.trace,ReviewTrace(kind="model_reply",
                    digest=digest(reply.model_dump(mode="json")) if reply and not invalid else digest(protocol_code),
                    code="received" if not invalid else protocol_code,
                    input_tokens=reply.input_tokens if reply else None,output_tokens=reply.output_tokens if reply else None)))
            record=self._update(execution,context,proposal,attempt,save_reply)
            paths=("review.invalid_protocol",) if invalid else ()
            if not invalid and not mounted and reply.tool_calls:
                paths = ("review.tool_not_mounted",)
            if not paths and not grouped:
                messages.append(assistant_message(reply))
            if not paths and reply.tool_calls:
                ids=[c.id for c in reply.tool_calls]
                if len(ids)!=len(set(ids)) or seen.intersection(ids):
                    self._update(execution,context,proposal,attempt,lambda r:stop(r,"failed","duplicate_review_tool_id"))
                    raise ReviewUnavailable("duplicate_review_tool_id")
                seen.update(ids)
                for call in reply.tool_calls:
                    execution.heartbeat(ttl_seconds=self.ttl_seconds)
                    def reserve_tool(r):
                        if used(r,"tool_calls")>=self.limits.max_tool_calls:return stop(r,"exhausted","review_tool_budget")
                        return change(r,tool_calls=r.tool_calls+1)
                    record=self._update(execution,context,proposal,attempt,reserve_tool)
                    if record.status=="exhausted":raise ReviewUnavailable(record.error_code)
                    public_validated = False
                    try:
                        if call.name not in mounted:
                            raise ContextError("tool is not mounted for this review")
                        if self.contract_guidance:
                            from src_test.domain.game.context import QUERY_TYPES
                            from .investigator_context import MODEL_RECORD
                            if call.name == "runtime_record" and self.semantic_version >= 3:
                                MODEL_RECORD.validate_python(call.arguments)
                            else:
                                query_type = next(kind for kind in QUERY_TYPES if kind.model_fields["kind"].default == call.name)
                                query_type.model_validate(call.arguments)
                            public_validated = True
                        data=invoke_model_read(self.contexts,execution.claim,frame.binding,call.name,call.arguments,
                                               scoped=self.semantic_version >= 3,protect=self.protect_actor_data)
                        exposure.tool(call.name,data,require_excerpt_text=self.semantic_version >= 5)
                        if self.semantic_version >= 5:
                            payload={"status":"ok","result":read_material(data, frame=frame)}
                        else:
                            view = semantic_query_view if self.semantic_version >= 2 else query_view
                            payload={"status":"ok","result":view(data) if self.semantic_view else data.model_dump(mode="json")}
                    except ValidationError as error:
                        spec=next((s for s in self.tools if s['name']==call.name),None)
                        if self.contract_guidance:
                            from .tool_contracts import argument_feedback, conversion_feedback
                            payload=conversion_feedback() if public_validated else argument_feedback(error,spec,tool=call.name)
                        else:payload=invalid_arguments(error,spec)
                    except ContextError as error:
                        if self.contract_guidance:
                            from .tool_contracts import read_feedback
                            payload=read_feedback(error,tool=call.name)
                        else:payload=read_rejection(error)
                    record=self._update(execution,context,proposal,attempt,lambda r:change(r,trace=(*r.trace,
                        ReviewTrace(kind="tool_result",digest=digest(payload),code="review_read_ok" if payload["status"]=="ok" else "review_read_rejected"))))
                    messages.append({"role":"tool","tool_call_id":call.id,"content":encoded(payload)})
                continue
            if not paths:
                try:
                    value = json.loads(reply.content)
                    if single_feedback:
                        result = decode_review_note(value, proposal, exposure, aliases,
                                                    approval_summary_only=approval_summary_only)
                    elif self.semantic_version >= 5:
                        result = decode_review_items(value, proposal, exposure, aliases, grouped=grouped, compact=compact)
                    else:
                        result = SemanticReviewResult.model_validate(value)
                    paths=self._paths(result,exposure,proposal,allow_context_only=self.semantic_version >= 8,
                                      require_approval_evidence=not approval_summary_only)
                except ReviewItemsError as error:paths=(str(error),)
                except (ValueError,RecursionError):paths=("review.json_or_schema_invalid",)
            if paths:
                record=self._repair(execution,context,proposal,attempt,paths)
                if record.status=="exhausted":raise ReviewUnavailable(record.error_code)
                feedback = {"review_validation_paths":paths,
                    "valid_evidence_ids":{"source_excerpt":sorted(exposure.values["source_excerpt_ids"]),
                        "game_event":sorted(exposure.values["event_ids"]),"check_result":sorted(exposure.values["check_ids"])},
                    "single_target_path_example":["disclosures","0","text"],
                    "instruction":"路径须为单一路径的分段数组；想引用未读摘录先调用 scenario_excerpt。修正协议后仍须完整审阅，不得自动批准。"}
                if self.semantic_version >= 5:
                    del feedback["single_target_path_example"]
                    feedback["instruction"] = ("用候选编号定位，例如 P1.受众。evidence 只填实际已读 ID。"
                                               "如 verdict 为 revise，每个问题须填写 revision_hint。")
                if approval_summary_only:
                    feedback.pop("valid_evidence_ids")
                    feedback["instruction"] = ("按 JSON Schema 返回。批准填写 verdict 和 summary。"
                                               "退回、拒绝或无法裁定填写 verdict 和 feedback。")
                elif aliases is not None:
                    known_aliases = {record_id: label for label, record_id in aliases.items()}
                    for kind, ids in feedback["valid_evidence_ids"].items():
                        feedback["valid_evidence_ids"][kind] = [known_aliases.get(ref, ref) for ref in ids]
                    feedback["instruction"] = ("引用首包已提供的材料并直接输出 JSON 结论。"
                                               "缺少会改变结论的证据时，用 revise 要求导演补充。")
                    if single_feedback:
                        feedback["instruction"] += ("退回时只用 verdict 和 feedback，一份意见可以提到多处。"
                                                    "批准时用 verdict、summary 和实际依据编号。")
                    elif grouped:
                        label = "F1.观察、F1.位置变更" if compact else "F1、F1.1"
                        feedback["instruction"] += f"{label}、P1 等填写在 target。缺少引用的修订意见可以省略 evidence。"
                messages.append({"role":"user","content":encoded(feedback)})
                continue
            decision=SettlementReviewDecision(review_id="review-"+digest([context.request_hash,self.profile.content_hash]),
                request_hash=context.request_hash,verdict="approve" if result.verdict=="approve" else (
                    "reject" if result.verdict=="reject" else "revise"),reason=result.summary)
            evaluation=ReviewEvaluation(request_hash=context.request_hash,proposal_hash=proposal.content_hash,result=result,decision=decision)
            continuation = None
            if grouped and result.verdict == "revise":
                note = (result.summary if single_feedback else
                        "\n\n".join(revision_issues(result.issues, proposal, labels, grouped=True, compact=compact)))
                version = candidate_number(record,proposal) if self.semantic_version >= 19 else record.request_count
                feedback = f"第 {version} 版审阅意见 · 需要修订\n{note}"
                continuation = ReviewContinuation(snapshot_hash=snapshot_hash, review_id=decision.review_id,
                    messages=packet, supplied_refs=supplied, labels=labels, feedback=feedback)
            def complete(r):
                return stop(change(r,results=(*r.results,evaluation),continuation=continuation),"decided",None)
            self._update(execution,context,proposal,attempt,complete)
            return evaluation


class BoundReviewer:
    """The adapter binds approval hashes; the model never supplies authority fields."""
    def __init__(self,service,execution,*,retry_failed=False):
        self.service,self.execution,self.retry_failed=service,execution,retry_failed
        self.last_evaluation=None

    def review(self,context,proposal):
        self.last_evaluation=self.service.review(self.execution,context,proposal,retry_failed=self.retry_failed)
        return self.last_evaluation.decision
