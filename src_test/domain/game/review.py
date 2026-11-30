"""Private semantic review contracts. Approval authority stays in the server adapter."""

from typing import Annotated, ClassVar, Literal

from pydantic import Field, model_serializer, model_validator

from .contracts import Contract, EvidenceReference, RecordID, Text, Version
from .context import FieldPart
from .settlement import ReviewRequired, SettlementProposal, SettlementReviewDecision
from .runtime_budget import BudgetStart, used
from src_test.domain.scenario.preparation import digest


class ReviewConflict(RuntimeError):pass
class ReviewBusy(ReviewConflict):pass
class ReviewUnavailable(ReviewRequired):
    def __init__(self,code):
        self.code=code
        super().__init__(code)


class ReviewIssue(Contract):
    category: Literal["disclosure_support","fact_status","phase_order","rule_basis","player_intent",
                      "duplicate_effect","npc_consistency","other"]
    target_path: Annotated[tuple[FieldPart,...],Field(max_length=8,description=
        '单一路径的分段数组，例如 ["disclosures","0","text"]。不是多个路径，也不是 ["disclosures.0.text"]；全局问题用 []。')] = ()
    explanation: Annotated[str,Field(min_length=1,max_length=1200)]
    revision_hint: Annotated[str,Field(max_length=1200)] = ""
    evidence: Annotated[tuple[EvidenceReference,...],Field(max_length=12)] = ()


class SemanticReviewResult(Contract):
    verdict: Literal["approve","revise","reject","uncertain"]
    summary: Annotated[str,Field(min_length=1,max_length=2000)]
    issues: Annotated[tuple[ReviewIssue,...],Field(max_length=12)] = ()
    evidence: Annotated[tuple[EvidenceReference,...],Field(max_length=24)] = ()

    @model_validator(mode="after")
    def coherent_verdict(self):
        if (self.verdict=="approve")!=(not self.issues):
            raise ValueError("approve has no unresolved issues; other verdicts need an issue")
        if self.verdict=="revise" and any(not issue.revision_hint.strip() for issue in self.issues):
            raise ValueError("revise requires an actionable revision hint for each issue")
        return self


class ReviewNote(Contract):
    """A single actionable opinion on a candidate that cannot be approved."""

    verdict: Literal["revise", "reject", "uncertain"]
    feedback: Annotated[Text, Field(max_length=2000)]
    issues: ClassVar[tuple[ReviewIssue, ...]] = ()
    evidence: ClassVar[tuple[EvidenceReference, ...]] = ()

    @property
    def summary(self):
        return self.feedback


class ReviewFeedback(Contract):
    review_id: RecordID
    request_hash: RecordID
    proposal_hash: RecordID
    summary: Text
    issues: tuple[ReviewIssue,...]
    # Optional for older stored feedback; this is a rejected candidate, never history.
    proposal: SettlementProposal | None = None
    candidate_labels: Literal["plain", "numbered"] | None = None
    candidate_version: Annotated[int, Field(strict=True,ge=1)] | None = None

    @model_serializer(mode="wrap")
    def preserve_legacy_feedback(self, handler):
        value = handler(self)
        if self.candidate_labels is None:
            value.pop("candidate_labels", None)
        if self.candidate_version is None:
            value.pop("candidate_version", None)
        return value

    @model_validator(mode="after")
    def bound_proposal(self):
        if self.proposal is not None and self.proposal.content_hash != self.proposal_hash:
            raise ValueError("revision material must match the reviewed proposal")
        return self


class ReviewLimits(Contract):
    max_model_calls: int = Field(default=8,strict=True,ge=1,le=30)
    max_tool_calls: int = Field(default=16,strict=True,ge=0,le=64)
    max_requests: int = Field(default=3,strict=True,ge=1,le=10)
    max_format_revisions: int = Field(default=1,strict=True,ge=0,le=3)
    max_semantic_revisions: int = Field(default=2,strict=True,ge=0,le=5)
    max_input_chars: int = Field(default=100000,strict=True,ge=6000,le=300000)
    max_total_input_chars: int = Field(default=600000,strict=True,ge=6000,le=2000000)
    max_output_chars: int = Field(default=20000,strict=True,ge=1000,le=60000)


class ReviewProfile(Contract):
    model: RecordID
    configuration_hash: RecordID
    prompt_hash: RecordID
    tools_hash: RecordID
    schema_hash: RecordID
    rule_profile_hash: RecordID
    limits: ReviewLimits

    @property
    def content_hash(self):return digest(self.model_dump(mode="json"))


class ReviewEvaluation(Contract):
    request_hash: RecordID
    proposal_hash: RecordID
    result: SemanticReviewResult | ReviewNote
    decision: SettlementReviewDecision


class ReviewTrace(Contract):
    kind: Literal["request","model_reserved","model_reply","tool_result","validation","interrupted"]
    digest: RecordID
    code: RecordID
    input_tokens: Version | None = None
    output_tokens: Version | None = None


class ReviewContinuation(Contract):
    snapshot_hash: RecordID
    review_id: RecordID
    messages: tuple[dict[str, str], ...] = Field(repr=False)
    supplied_refs: tuple[RecordID, ...]
    labels: dict[RecordID, RecordID]
    feedback: Text


class ReviewWork(Contract):
    schema_version: Literal["semantic-review-1"] = "semantic-review-1"
    session_id: RecordID
    turn_id: RecordID
    base_state_version: Version
    bundle_hash: RecordID
    profile: ReviewProfile
    status: Literal["running","calling","decided","failed","exhausted"]
    execution_id: RecordID = Field(repr=False)
    attempt_id: RecordID | None = Field(default=None,repr=False)
    active_call_id: RecordID | None = Field(default=None,repr=False)
    request_hash: RecordID
    reserved_calls: Version = 0
    tool_calls: Version = 0
    request_count: Version = 0
    format_revisions: Version = 0
    total_input_chars: Version = 0
    budget_start: BudgetStart | None = None
    results: tuple[ReviewEvaluation,...] = ()
    applied_feedback_ids: tuple[RecordID,...] = ()
    trace: tuple[ReviewTrace,...] = ()
    error_code: RecordID | None = None
    continuation: ReviewContinuation | None = Field(default=None, repr=False)

    @model_serializer(mode="wrap")
    def stored_shape(self, handler):
        value = handler(self)
        if self.budget_start is None:
            value.pop("budget_start", None)
        if self.continuation is None:
            value.pop("continuation", None)
        return value

    @model_validator(mode="after")
    def bounded_lifecycle(self):
        if (self.attempt_id is not None)!=(self.status in ("running","calling")):
            raise ValueError("only active review work has an attempt")
        if (self.active_call_id is not None)!=(self.status=="calling"):
            raise ValueError("only outstanding review calls have reservations")
        limits=self.profile.limits
        if (used(self,"reserved_calls")>limits.max_model_calls or used(self,"tool_calls")>limits.max_tool_calls
                or used(self,"request_count")>limits.max_requests or self.format_revisions>limits.max_format_revisions
                or used(self,"total_input_chars")>limits.max_total_input_chars
                or used(self,"semantic_revisions",len(self.applied_feedback_ids))>limits.max_semantic_revisions):
            raise ValueError("durable review budget exceeded")
        if len({r.request_hash for r in self.results})!=len(self.results):
            raise ValueError("review results must have unique bindings")
        if self.continuation and not any(r.decision.review_id == self.continuation.review_id
                                         and r.result.verdict == "revise" for r in self.results):
            raise ValueError("review continuation must reference a saved revision")
        return self


VERIFIED_RULE_PROFILE={
    "rules_version":"coc7-basic-1",
    "authority":"current_program_capabilities_not_complete_rulebook",
    "supported":["bounded_dice_expression","percentile_regular_hard_extreme_bonus_penalty",
        "basic_sanity_calculation","magic_point_spend_without_automatic_hp_substitution"],
    "invariants":["saved_rolls_cannot_be_changed_or_selectively_dropped",
        "effects_wait_for_reviewed_settlement","confirmation_is_not_success",
        "statements_and_hypotheses_are_not_world_truth"],
    "settlement_mechanics":{
        "check_ids":"服务端填写完整已保存计算列表，批准后由 B-008 在同一事务自动应用一次效果。",
        "not_model_writable":["applied_state_version","expected_state_version","check_outcome"],
        "steps":"仅为语义发生、状态、知识与阶段操作；没有手动 apply_check 步骤，不因未写 applied_state_version 就判遗漏结算。",
    },
    "optional_gameplay_capabilities":{
        "authority":"only_when_explicitly_prepared_in_room_opening",
        "state":"gameplay/current; opportunity usage is saved with the check, not a narrative event",
        "steps":["advance_time","transfer_cash","transfer_quantity","set_condition"],
        "rules":"USD cents transfer conserves balances; quantity splitting conserves stock; explicit timers expire on committed time advance; policy counters use committed day/night and survive turn changes",
        "review":"Verify applicability, actual occurrence evidence, time/duration, policy binding and audience; an omitted opportunity_id cannot make the same limited action a new unlimited one. A Director may estimate vague action duration with a justified occurrence and explicit distinction from source facts, without violating stated minimums; missing initial cash/clock/policy is not permission to invent it.",
        "not_supported":"not full combat, insanity, automatic plot progression or arbitrary currency issuance",
    },
    "not_verified":["pushed_roll_eligibility_and_fumble_exceptions","full_combat","full_insanity",
        "scenario_specific_rule_not_supported_by_provided_sources"],
    "instruction":"缺少已核验规则依据时保留不确定；不能以模型记忆补成正式规则。该声明不是新的剧情限制。",
    "encounter_capability": (
        "仅受信开局启用。校验交锋时机、反应选择、轮推进、来源和受众。"
        "使用已存 encounter 与 related_rolls；攻击骰通过与命中是两个字段。"
        "每项交锋、SAN和推进轮都要有引用其check_id的rule_result。"
        "模组伤害、掩体代价、反击和先手按该房间配置；发作结束轮与疯狂结束分钟分开。"
        "角色或NPC的剧情反应由实际事件与审阅确定。"
    ),
    "reward_capability": (
        "奖励使用受信开局的来源和资格事实。调查结束可以保留谜团，"
        "需要完成委托或得到某一项答复的奖励须分别核对真实行为与获知内容。"
        "核对保存的奖励证据、变化及rule_result绑定，披露不得提前宣布未发生的支付。"
    ),
}
