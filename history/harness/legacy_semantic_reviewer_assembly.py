"""Historical review prompt generator and explicit legacy compatibility assembly.

Normal scene runtime reads verified snapshots instead of executing this ladder.
"""

from .resources import HARNESS_ROOT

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
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_exposure import Exposure
from .director_runner import encoded
from .review_context import proposal_source_refs, review_messages
from src_test.service.harness.model_messages import assistant_message, validated_reply
from src_test.service.harness.tool_feedback import invalid_arguments, read_rejection, place_execution_budget
from src_test.service.harness.investigator_context import invoke_model_read, scoped_record_tools
from src_test.service.harness.compact_input import compact_view
from src_test.service.harness.material_view import read_material
from src_test.service.harness.review_items import (
    REVIEW_DECISION_REPLY, SINGLE_FEEDBACK_REPLY, ReviewItemsError, decode_review_items, decode_review_note,
    review_item_schema, revision_issues,
)
from src_test.service.harness.review_packet import evidence_packet, proposal_evidence


def initialize_reviewer(self,work_factory,model,*,limits=None,contexts=None,runtime_budget=None,semantic_view=False,
             semantic_version=4, protect_actor_data=False, contract_guidance=False, snapshot_version=None):
    from src_test.service.harness.runtime_budget import RuntimeBudget
    self.runtime_budget=runtime_budget or RuntimeBudget()
    self.work_factory,self.model=work_factory,model
    self.limits=limits or ReviewLimits()
    self.contexts=contexts or ContextManager(work_factory)
    self.tools=self.contexts.tool_specs()
    allowed={t["name"] for t in ContextManager.tool_specs()}
    if any(t["name"] not in allowed for t in self.tools):
        raise ValueError("semantic review requires the base read-only tool scope")
    self.prompt=((HARNESS_ROOT / "prompts")/"semantic_review_v3.md").read_text(encoding="utf-8")
    self.prompt+="\n"+((HARNESS_ROOT / "prompts")/"knowledge_projection.md").read_text(encoding="utf-8")
    self.profile=ReviewProfile(model=model.model,configuration_hash=model.configuration_hash,
        prompt_hash=digest(self.prompt),tools_hash=digest(self.tools),schema_hash=digest(SemanticReviewResult.model_json_schema()),
        rule_profile_hash=digest(VERIFIED_RULE_PROFILE),limits=self.limits)
    self.semantic_view = semantic_view
    self.semantic_version = semantic_version if semantic_view else 0
    self.contract_guidance = contract_guidance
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
    if semantic_view:
        self.previous_profile = self.profile
        self.prompt = ((HARNESS_ROOT / "prompts") / "review_semantic.md").read_text(encoding="utf-8")
        self.profile = self.profile.model_copy(update={
            "prompt_hash": digest({"view": "review-semantic-1", "prompt": self.prompt}),
        })
        if self.semantic_version >= 2:
            self.previous_semantic_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts") / "semantic_input.md"
            self.prompt += "\n" + guidance.read_text(encoding="utf-8")
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-semantic-2", "prompt": self.prompt}),
            })
        if self.semantic_version >= 3:
            self.pre_actor_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts") / "investigator_input.md"
            self.prompt += "\n" + guidance.read_text(encoding="utf-8")
            self.tools = scoped_record_tools(self.tools)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-semantic-3", "prompt": self.prompt}),
                "tools_hash": digest(self.tools),
            })
        if self.semantic_version >= 4:
            self.pre_compact_profile = self.profile
            guidance = (HARNESS_ROOT / "prompts") / "compact_input.md"
            self.prompt += "\n" + guidance.read_text(encoding="utf-8")
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-semantic-4", "prompt": self.prompt}),
            })
        if self.semantic_version >= 5:
            self.pre_items_profile = self.profile
            self.prompt = ((HARNESS_ROOT / "prompts") / "review_items.md").read_text(encoding="utf-8")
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
            self.prompt = ((HARNESS_ROOT / "prompts") / "review_evidence.md").read_text(encoding="utf-8")
            self.tools = ()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-evidence-packet-8", "prompt": self.prompt}),
                "tools_hash": digest(self.tools),
            })
        if self.semantic_version >= 9:
            self.pre_grouped_profile = self.profile
            self.prompt = ((HARNESS_ROOT / "prompts") / "review_grouped_proposal.md").read_text(encoding="utf-8")
            self.schema = review_item_schema(grouped=True)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-grouped-9", "prompt": self.prompt}),
                "schema_hash": digest(self.schema),
            })
        if self.semantic_version >= 10:
            self.pre_compact_settlement_profile = self.profile
            self.prompt += "\n\n" + ((HARNESS_ROOT / "prompts") / "review_settlement.md").read_text(
                encoding="utf-8").strip()
            self.schema = review_item_schema(grouped=True, compact=True)
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-settlement-10", "prompt": self.prompt}),
                "schema_hash": digest(self.schema),
            })
        if self.semantic_version >= 11:
            self.pre_shared_evidence_profile = self.profile
            prompts = (HARNESS_ROOT / "prompts")
            self.prompt = "\n\n".join((prompts / name).read_text(encoding="utf-8").strip()
                for name in ("review_grouped_proposal.md", "review_shared_evidence.md"))
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-shared-evidence-11", "prompt": self.prompt}),
            })
        if self.semantic_version >= 12:
            self.pre_single_feedback_profile = self.profile
            self.prompt = ((HARNESS_ROOT / "prompts") / "review_single_feedback.md").read_text(
                encoding="utf-8").strip()
            self.schema = SINGLE_FEEDBACK_REPLY.json_schema()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-single-feedback-12", "prompt": self.prompt}),
                "schema_hash": digest(self.schema),
            })
        if self.semantic_version >= 13:
            self.pre_approval_summary_profile = self.profile
            self.prompt = ((HARNESS_ROOT / "prompts") / "review_decision_only.md").read_text(
                encoding="utf-8").strip()
            self.schema = REVIEW_DECISION_REPLY.json_schema()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-approval-summary-13", "prompt": self.prompt}),
                "schema_hash": digest(self.schema),
            })
        if self.semantic_version >= 14:
            self.pre_agent_push_profile = self.profile
            self.prompt += "\n\n" + ((HARNESS_ROOT / "prompts") / "review_agent_push.md").read_text(
                encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-agent-push-14", "prompt": self.prompt}),
            })
        if self.semantic_version >= 15:
            self.pre_scene_consistency_profile = self.profile
            self.prompt += "\n\n" + ((HARNESS_ROOT / "prompts") / "review_scene_consistency.md").read_text(
                encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-scene-consistency-15", "prompt": self.prompt}),
            })
        if self.semantic_version >= 16:
            self.pre_cross_scene_profile = self.profile
            self.prompt += "\n\n" + ((HARNESS_ROOT / "prompts") / "review_cross_scene.md").read_text(
                encoding="utf-8").strip()
            self.profile = self.profile.model_copy(update={
                "prompt_hash": digest({"view": "review-cross-scene-16", "prompt": self.prompt}),
            })
    if self.semantic_version >= 17:
        self.pre_scene_mode_profile = self.profile
        prompts = (HARNESS_ROOT / "prompts")
        self.prompt = "\n\n".join((prompts/name).read_text(encoding="utf-8").strip() for name in
            ("review_scene.md", "review_agent_push.md", "review_scene_input.md"))
        self.profile = self.profile.model_copy(update={"prompt_hash":digest([self.prompt,"scene-review-17"])})
    if self.semantic_version >= 18:
        self.pre_plain_labels_profile = self.profile
        prompts = (HARNESS_ROOT / "prompts")
        self.prompt = "\n\n".join((prompts/name).read_text(encoding="utf-8").strip() for name in
            ("review_scene_fp.md", "review_agent_push_fp.md", "review_scene_input_fp.md"))
        self.fact_summary_prompt = (prompts/"review_fact_summary_fp.md").read_text(encoding="utf-8").strip()
        self.profile = self.profile.model_copy(update={"prompt_hash":digest([
            self.prompt, self.fact_summary_prompt, "scene-review-fp-18"])})
    if self.semantic_version >= 19:
        self.pre_numbered_labels_profile = self.profile
        prompts = (HARNESS_ROOT / "prompts")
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
    self.ttl_seconds=max(300,math.ceil(model.timeout_seconds)+60)
    if self.ttl_seconds>3600:raise ValueError("review timeout leaves no bounded lease margin")
