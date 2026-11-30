"""Private narration work and semantic approval, never player-supplied authority."""

from typing import Annotated, Literal

from pydantic import Field, model_serializer, model_validator

from .contracts import Contract, RecordID, Version
from .narration import NarrationFact
from .runtime_budget import BudgetStart, used


class NarrationConflict(RuntimeError):
    pass


class NarrationBusy(NarrationConflict):
    pass


class NarrationLimit(RuntimeError):
    pass


class OutputIssue(Contract):
    category: Literal["unsupported_addition", "altered_meaning", "audience", "missing_disclosure", "source_problem", "other"]
    explanation: Annotated[str, Field(min_length=1, max_length=1200)]
    revision_hint: Annotated[str, Field(min_length=1, max_length=1200)]
    quote: Annotated[str, Field(max_length=400)] = ""
    supporting_refs: Annotated[tuple[RecordID, ...], Field(max_length=12)] = ()


class OutputUnitCheck(Contract):
    unit_id: RecordID
    relation: Literal['supported','expression_only','addition','uncertain']
    supporting_refs: Annotated[tuple[RecordID,...],Field(max_length=12)] = ()
    explanation: Annotated[str,Field(min_length=1,max_length=400)]


class OutputDisclosureCheck(Contract):
    ref: RecordID
    status: Literal['preserved','omitted','uncertain']
    explanation: Annotated[str,Field(min_length=1,max_length=400)]


class OutputCoverage(Contract):
    unit_checks: Annotated[tuple[OutputUnitCheck,...],Field(max_length=128)]
    disclosure_checks: Annotated[tuple[OutputDisclosureCheck,...],Field(max_length=64)]


class OutputReview(Contract):
    verdict: Literal["approve", "revise", "reject", "uncertain"]
    summary: Annotated[str, Field(min_length=1, max_length=1600)]
    issues: Annotated[tuple[OutputIssue, ...], Field(max_length=12)] = ()
    supporting_refs: Annotated[tuple[RecordID, ...], Field(max_length=32)] = ()
    coverage: OutputCoverage | None = Field(default=None,description=
        'approve 必须覆盖全部 review_units 和本轮批准披露；非批准可以先给明确问题而省略覆盖。')

    @model_serializer(mode='wrap')
    def preserve_legacy(self,handler):
        data=handler(self)
        if self.coverage is None:data.pop('coverage',None)
        return data

    @classmethod
    def wire_schema(cls):
        schema=cls.model_json_schema()
        schema['allOf']=[{'if':{'properties':{'verdict':{'const':'approve'}}},
            'then':{'required':['coverage'],'properties':{'coverage':{'$ref':'#/$defs/OutputCoverage'}}}}]
        return schema

    @model_validator(mode="after")
    def coherent(self):
        if (self.verdict == "approve") != (not self.issues):
            raise ValueError("approval has no unresolved issue; other verdicts need an issue")
        return self


class NarrationLimits(Contract):
    max_model_calls: int = Field(default=12, strict=True, ge=1, le=60)
    max_tool_calls: int = Field(default=16, strict=True, ge=0, le=64)
    max_revisions: int = Field(default=2, strict=True, ge=0, le=8)
    max_format_revisions: int = Field(default=2, strict=True, ge=0, le=4)
    max_input_chars: int = Field(default=100000, strict=True, ge=4000, le=300000)
    max_total_input_chars: int = Field(default=600000, strict=True, ge=4000, le=2000000)
    max_output_chars: int = Field(default=8000, strict=True, ge=100, le=20000)
    max_groups: int = Field(default=30, strict=True, ge=1, le=30)


class OutputEvaluation(Contract):
    input_hash: RecordID
    candidate_hash: RecordID
    result: OutputReview


class NarrationGroup(Contract):
    character_ids: tuple[RecordID, ...]
    input_hash: RecordID
    status: Literal["pending", "draft", "approved", "approved_source", "fallback", "blocked"] = "pending"
    draft: Annotated[str, Field(max_length=20000)] | None = None
    exposed_history: tuple[NarrationFact, ...] = ()
    evaluations: tuple[OutputEvaluation, ...] = ()
    feedback: OutputEvaluation | None = None
    consumed_feedback: tuple[RecordID, ...] = ()
    output_text: Annotated[str, Field(max_length=20000)] | None = None
    error_code: RecordID | None = None

    @model_validator(mode="after")
    def group_lifecycle(self):
        if not self.character_ids or self.character_ids != tuple(sorted(set(self.character_ids))):
            raise ValueError("narration group must be canonical")
        if (self.output_text is not None) != (self.status in ("approved", "approved_source", "fallback")):
            raise ValueError("only approved/fallback groups contain output")
        if len({e.input_hash for e in self.evaluations}) != len(self.evaluations):
            raise ValueError("output review cache keys must be unique")
        return self


class NarrationWork(Contract):
    schema_version: Literal["narration-work-1"] = "narration-work-1"
    session_id: RecordID
    turn_id: RecordID
    receipt_id: RecordID
    state_version: Version
    profile_hash: RecordID
    limits: NarrationLimits
    status: Literal["running", "calling", "ready", "completed", "blocked"]
    lease_id: RecordID = Field(repr=False)
    attempt_id: RecordID | None = Field(default=None, repr=False)
    active_call_id: RecordID | None = Field(default=None, repr=False)
    call_role: Literal["narrator", "output_review"] | None = None
    reserved_calls: Version = 0
    tool_calls: Version = 0
    revisions: Version = 0
    format_revisions: Version = 0
    total_input_chars: Version = 0
    budget_start: BudgetStart | None = None
    groups: tuple[NarrationGroup, ...]
    trace_hashes: tuple[RecordID, ...] = ()
    approved_narration_id: RecordID | None = None
    message_ids: tuple[RecordID, ...] = ()
    recipient_users: tuple[tuple[RecordID, ...], ...] = ()
    error_code: RecordID | None = None

    @model_serializer(mode="wrap")
    def legacy_shape(self, handler):
        value = handler(self)
        if self.budget_start is None:
            value.pop("budget_start", None)
        return value

    @model_validator(mode="after")
    def lifecycle(self):
        if (self.attempt_id is not None) != (self.status in ("running", "calling", "ready")):
            raise ValueError("only active narration has an attempt owner")
        if (self.active_call_id is not None) != (self.status == "calling") or (self.call_role is not None) != (self.status == "calling"):
            raise ValueError("only calling narration has a reservation")
        if (used(self,"reserved_calls") > self.limits.max_model_calls or used(self,"tool_calls") > self.limits.max_tool_calls
                or used(self,"revisions") > self.limits.max_revisions or used(self,"format_revisions") > self.limits.max_format_revisions
                or used(self,"total_input_chars") > self.limits.max_total_input_chars or len(self.groups) > self.limits.max_groups):
            raise ValueError("narration budget exceeded")
        if len({g.character_ids for g in self.groups}) != len(self.groups):
            raise ValueError("duplicate narration group")
        return self


class NarrationResult(Contract):
    status: Literal["completed", "needs_evidence", "stopped"]
    turn_id: RecordID
    approved_narration_id: RecordID | None = None
    message_ids: tuple[RecordID, ...] = ()
    fallback_groups: Version = 0
    error_code: RecordID | None = None
