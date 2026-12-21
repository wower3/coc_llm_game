"""Durable model work, isolated from approved game facts and player narration."""

from typing import Annotated, Literal, Protocol

from pydantic import Field, JsonValue, model_serializer, model_validator

from .contracts import ActionProposal, Contract, DirectorProposal, ProgressAssessment, RecordID, Text, Version
from .checks import CheckRequest
from .settlement import InvestigatorValueEvidence, SettlementProposal
from .review import ReviewFeedback
from .runtime_budget import BudgetStart, used
from .summary import SummaryReference
from src_test.domain.scenario.preparation import digest


class DirectorConflict(RuntimeError):pass
class DirectorBusy(DirectorConflict):pass
class DirectorModelUnavailable(RuntimeError):pass
class DirectorModelError(RuntimeError):
    def __init__(self,message="Director request failed",*,code="model_request_failed",diagnostics=None):
        self.code=code
        self.diagnostics={}
        for key,value in (diagnostics or {}).items():
            if key in ("input_tokens","output_tokens","reasoning_tokens","max_output_tokens") and type(value) is int and value>=0:
                self.diagnostics[key]=value
            elif key=="reasoning_present" and type(value) is bool:self.diagnostics[key]=value
            elif key=="finish_reason" and value in ("length","stop","tool_calls","content_filter"):
                self.diagnostics[key]=value
            elif key=="transport_attempts" and type(value) is int and 1<=value<=3:self.diagnostics[key]=value
            elif key=="connection_retries" and type(value) is int and 0<=value<=2:self.diagnostics[key]=value
            elif key=="transport_phase" and value in ("unknown","tcp","tls","request","response"):
                self.diagnostics[key]=value
            elif key=="request_send_state" and value in ("not_started","started","unknown"):
                self.diagnostics[key]=value
            elif key=="transport_error_type" and value in ("ConnectTimeout","ReadTimeout","WriteTimeout","PoolTimeout",
                    "ConnectError","ReadError","WriteError","CloseError","RemoteProtocolError","LocalProtocolError","ProxyError","RequestError"):
                self.diagnostics[key]=value
            elif key=="transport_cause" and value in ("certificate","ssl_eof","ssl_protocol","dns_temporary",
                    "dns_permanent","connection_reset","connection_refused","timeout","unknown"):
                self.diagnostics[key]=value
            elif key=="retry_stop" and value in ("window_exhausted","permanent_error","not_connect_error",
                    "after_send_or_unknown","attempt_limit","retrying_connection","response"):
                self.diagnostics[key]=value
        super().__init__(message)
class DirectorProtocolError(RuntimeError):
    _STAGES = frozenset({
        "response_json", "response_choice", "assistant_message", "assistant_content",
        "tool_call", "tool_arguments_json", "tool_arguments_shape", "tool_fields",
        "usage_metadata", "reply_fields", "reply_serialization", "truncated_metadata",
    })
    _REASONS = frozenset({
        "json_syntax", "invalid_encoding", "schema_validation", "missing_field",
        "missing_choice", "invalid_type", "invalid_value",
    })

    def __init__(self,message="invalid model protocol",*,code="invalid_model_protocol",
                 stage=None, reason=None, tool_index=None):
        self.code=code
        self.diagnostics = {}
        if isinstance(stage, str) and stage in self._STAGES and isinstance(reason, str) and reason in self._REASONS:
            self.diagnostics.update(protocol_stage=stage, protocol_reason=reason)
            if stage.startswith("tool_") and type(tool_index) is int and 0 <= tool_index < 8:
                self.diagnostics["tool_index"] = tool_index
        super().__init__(message)

    @property
    def trace_code(self):
        if not self.diagnostics:
            return "invalid_model_protocol"
        return "invalid_model_protocol." + self.diagnostics["protocol_stage"] + "." + self.diagnostics["protocol_reason"]


class DirectorLimits(Contract):
    max_model_calls: int = Field(default=6,strict=True,ge=1,le=100)
    max_tool_calls: int = Field(default=16,strict=True,ge=0,le=64)
    max_revisions: int = Field(default=2,strict=True,ge=0,le=20)
    max_input_chars: int = Field(default=100000,strict=True,ge=6000,le=400000)
    max_total_input_chars: int = Field(default=400000,strict=True,ge=6000,le=2000000)
    max_output_chars: int = Field(default=24000,strict=True,ge=1000,le=100000)


class DirectorDraft(Contract):
    assessment: ProgressAssessment
    proposal: DirectorProposal
    rule_considerations: Annotated[tuple[Text,...],Field(max_length=8)] = ()


class SceneDirectorDraft(Contract):
    proposal: DirectorProposal
    rule_considerations: Annotated[tuple[Text,...],Field(max_length=8)] = ()


class DirectorConclusion(Contract):
    """References the saved unapproved proposal; never duplicates pending facts."""
    assessment: ProgressAssessment = Field(description="依据当前已确认进度；supporting_event_ids 只引用已读的已发生历史，不能填本轮待审 ID。")
    staged_proposal_hash: str = Field(pattern=r"^[a-f0-9]{64}$", description="propose_reply 或 propose_settlement 返回的当前待审提案哈希，不是批准。")
    action: ActionProposal
    rule_considerations: Annotated[tuple[Text,...],Field(max_length=8)] = ()


class DirectorToolCall(Contract):
    id: RecordID
    name: RecordID
    arguments: dict[str,JsonValue]


class DirectorReply(Contract):
    content: str = ""
    tool_calls: Annotated[tuple[DirectorToolCall,...],Field(max_length=8)] = ()
    input_tokens: Version | None = None
    output_tokens: Version | None = None
    reasoning_content: str | None = Field(default=None, repr=False, exclude=True, max_length=120000)
    reasoning_tokens: Version | None = None
    reasoning_present: bool = False


class DirectorProfile(Contract):
    model: RecordID
    configuration_hash: RecordID
    prompt_hash: RecordID
    tools_hash: RecordID
    schema_hash: RecordID
    limits: DirectorLimits

    @property
    def content_hash(self):return digest(self.model_dump(mode="json"))


class ProvidedReferences(Contract):
    source_excerpt_ids: tuple[RecordID,...] = ()
    event_ids: tuple[RecordID,...] = ()
    check_ids: tuple[RecordID,...] = ()
    entity_ids: tuple[RecordID,...] = ()
    phase_ids: tuple[RecordID,...] = ()
    event_definition_ids: tuple[RecordID,...] = ()


class DirectorTrace(Contract):
    kind: Literal["model_reserved","model_reply","tool_reserved","tool_result","validation","interrupted",
                  "confirmation_resume"]
    digest: RecordID
    code: RecordID
    input_tokens: Version | None = None
    output_tokens: Version | None = None


def director_work_id(turn_id):
    return "director-" + digest(turn_id)


class PreparedIntent(Contract):
    name: Literal["modify_value", "prepare_state", "prepare_condition_change", "prepare_progress"]
    arguments: dict[str, JsonValue]
    destination: tuple[RecordID, RecordID] | None = None


class DirectorToolState(Contract):
    binding: str
    loaded: tuple[RecordID, ...]
    prepared: dict[RecordID, PreparedIntent]
    memory_sources: dict[RecordID, SummaryReference]
    last_operations: tuple[RecordID, ...] = ()


class DirectorRun(Contract):
    schema_version: Literal["director-work-1"] = "director-work-1"
    session_id: RecordID
    turn_id: RecordID
    character_id: RecordID
    base_state_version: Version
    bundle_hash: RecordID
    profile: DirectorProfile
    status: Literal["running","calling","waiting_input","revision_pending","draft_ready","failed","exhausted"]
    execution_id: RecordID = Field(repr=False)
    attempt_id: RecordID | None = Field(default=None,repr=False)
    active_call_id: RecordID | None = Field(default=None,repr=False)
    reserved_calls: Version = 0
    tool_calls: Version = 0
    revisions: Version = 0
    total_input_chars: Version = 0
    budget_start: BudgetStart | None = None
    exposure: ProvidedReferences = Field(default_factory=ProvidedReferences)
    combat_context: dict[str, JsonValue] | None = Field(default=None, repr=False, exclude_if=lambda v: v is None)
    tool_history: tuple[str, ...] = Field(default=(), repr=False)
    tool_state: DirectorToolState | None = Field(default=None, repr=False)
    trace: tuple[DirectorTrace,...] = ()
    validation_paths: tuple[RecordID,...] = ()
    error_code: RecordID | None = None
    draft: DirectorDraft | SceneDirectorDraft | None = None
    action_bindings: dict[str,CheckRequest] = Field(default_factory=dict)
    pending_roll_id: RecordID | None = None
    staged_proposal: SettlementProposal | None = None
    review_feedback: ReviewFeedback | None = None
    investigator_value_evidence: tuple[InvestigatorValueEvidence, ...] = ()
    scene_routes: dict[RecordID, dict[str, JsonValue]] = Field(default_factory=dict, max_length=64)

    @model_serializer(mode="wrap")
    def omit_inactive_roll_pointer(self, handler):
        value = handler(self)
        if self.budget_start is None:
            value.pop("budget_start", None)
        if self.pending_roll_id is None:
            value.pop("pending_roll_id", None)
        if not self.investigator_value_evidence:
            value.pop("investigator_value_evidence", None)
        if not self.tool_history:
            value.pop("tool_history", None)
        if self.tool_state is None:
            value.pop("tool_state", None)
        if not self.scene_routes:
            value.pop("scene_routes", None)
        return value

    @model_validator(mode="after")
    def lifecycle(self):
        if (self.attempt_id is not None)!=(self.status in ("running","calling")):
            raise ValueError("only active model work has an attempt owner")
        if (self.active_call_id is not None)!=(self.status=="calling"):
            raise ValueError("only an outstanding model call has a call reservation")
        if (self.draft is not None)!=(self.status=="draft_ready"):
            raise ValueError("only draft_ready contains a candidate")
        limits=self.profile.limits
        if used(self,"reserved_calls")>limits.max_model_calls or used(self,"tool_calls")>limits.max_tool_calls or used(self,"revisions")>limits.max_revisions:
            raise ValueError("durable Director budget exceeded")
        if used(self,"total_input_chars")>limits.max_total_input_chars:
            raise ValueError("durable input budget exceeded")
        return self


class DirectorModel(Protocol):
    model: str
    configuration_hash: str
    timeout_seconds: float

    def respond(self,messages:list[dict],tools:tuple[dict,...])->DirectorReply:...
