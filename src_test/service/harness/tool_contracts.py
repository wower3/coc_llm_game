"""Versioned public contracts for the short-tool adapters, without narrative routing."""
from typing import Annotated, Literal
import re

from pydantic import Field, StrictBool, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from src_test.domain.game.context import ContextRecordUnavailable
from src_test.domain.game.contracts import Contract, RecordID
from . import short_tools as old
from .atomic_tools import ConditionChange
from .investigator_context import InvestigatorReadRejected
from .tool_feedback import invalid_arguments
from .event_references import HISTORY_REFERENCE


QualifiedRef = Annotated[str, StringConstraints(strip_whitespace=True,
    pattern=r"^(?:occurrence|check|world|npc|inventory|knowledge|confirmation|gameplay|opportunity)/\S[\s\S]{0,127}$")]
BareRef = Annotated[str, StringConstraints(strip_whitespace=True, max_length=128,
    pattern=r"^(?:occurrence|check|knowledge|confirmation)-[^/]+$")]
SmallText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
DiceText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
IndexCursor = Annotated[str, Field(max_length=96)]
Position = Annotated[int, Field(strict=True, ge=0)]
ATTRIBUTE_KEYS = ("strength", "dexterity", "constitution", "intelligence", "power", "education", "size", "appearance")


class ReadRecord(old.ReadRecord):
    ref: Annotated[QualifiedRef | BareRef, Field(description=
        "运行记录引用：使用collection/实际记录ID，如npc/npc_example、world/current。"
        "仅check-、occurrence-、knowledge-、confirmation-开头的既有运行ID可省略类别。"
        "find_scenario返回的剧本read_ref交给read_scenario。")]
    field: Annotated[tuple[old.FieldPart, ...], Field(max_length=6,
        description="逐层的实际字段名数组，如[\"current\",\"location_id\"]；不自动展开点号，不支持星号。省略则读取完整记录。")] = ()


class ReadHistoryRecord(ReadRecord):
    ref: Annotated[QualifiedRef | BareRef | Annotated[str, StringConstraints(pattern=r"^H[1-9][0-9]{0,2}(?:\.[1-9][0-9]{0,2})?$")],
        Field(description="运行记录引用同read_record；也可使用本轮历史F旁实际给出的H短引用，如H1、H4.2。"
              "每个短引用只对应一条已发生记录；已给出的F可直接使用，无需先重复查询。")]


class FindScenario(old.FindScenario):
    text: SmallText | None = None
    after: IndexCursor | Position | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 8
    model_config = {"json_schema_extra": {"allOf": [{
        "if": {"required": ["document", "text"], "properties": {
            "document": {"type": "string"}, "text": {"type": "string"}}},
        "then": {"properties": {"after": {"type": ["integer", "null"], "minimum": 0},
                                 "limit": {"maximum": 10}}},
        "else": {"properties": {"after": {"type": ["string", "null"], "maxLength": 96}}}
    }]}}

    @model_validator(mode="after")
    def cursor_matches_mode(self):
        if self.document is not None and self.text is not None:
            if self.after is not None and type(self.after) is not int:
                raise PydanticCustomError("source_search_cursor", "source_search_cursor")
            if self.limit > 10:
                raise PydanticCustomError("source_search_limit", "source_search_limit")
        elif self.after is not None and not isinstance(self.after, str):
            raise PydanticCustomError("scenario_index_cursor", "scenario_index_cursor")
        return self


class FindRoomScenario(old.FindScenario):
    text: SmallText | None = None
    document: None = None
    after: IndexCursor | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 8


class FindSceneScenario(FindRoomScenario):
    collection: Literal["sources", "events", "entities", "excerpts", "constraints"] = "excerpts"


class ReadScenario(old.ReadScenario):
    ref: Annotated[str, StringConstraints(pattern=r"^(?:[a-z][a-z0-9_.-]{0,95}|keeper:[0-9]{1,9})$"),
                   Field(description="使用目录返回的read_ref；它是剧本资料引用，不是运行记录路径。")]
    start: Position = 0
    limit: Annotated[int, Field(strict=True, ge=1, le=6000)] = 1800
    after_match: Annotated[int, Field(strict=True, ge=-1)] = -1


class ReadHistory(old.ReadHistory):
    after: Position = 0
    limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 8


class ReadKnowledge(old.ReadKnowledge):
    limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 8


class ReadInvestigatorValue(old.ReadInvestigatorValue):
    minimum: Position | None = None
    model_config = {"json_schema_extra": {"allOf": [{
        "if": {"required": ["kind"], "properties": {"kind": {"const": "attribute"}}},
        "then": {"properties": {"key": {"enum": list(ATTRIBUTE_KEYS)}}}
    }]}}

    @model_validator(mode="after")
    def canonical_attribute(self):
        if self.kind == "attribute" and self.key not in ATTRIBUTE_KEYS:
            raise PydanticCustomError("canonical_attribute_key", "canonical_attribute_key")
        return self


def _one_check_schema():
    variants = []
    for selected in ("skill", "attribute", "luck", "dice", "san"):
        properties = {key: {"const": False} if key == "luck" else {"type": "null"}
                      for key in ("skill", "attribute", "luck", "dice", "san") if key != selected}
        properties[selected] = {"const": True} if selected == "luck" else {"type": "array" if selected == "san" else "string"}
        variants.append({"required": [selected], "properties": properties})
    return {"oneOf": variants, "allOf": [{
        "if": {"required": ["push"], "properties": {"push": {"const": True}}},
        "then": {"required": ["risk"], "properties": {"risk": {"type": "string", "minLength": 1},
                    "required": {"const": False}}, "anyOf": [{"required": ["skill"], "properties": {"skill": {"type": "string"}}},
                                                             {"required": ["attribute"], "properties": {"attribute": {"type": "string"}}}]}
    }]}


class AgentCheck(old.AgentCheck):
    luck: StrictBool = False
    dice: Annotated[DiceText, Field(description="独立掷骰，只返回点数。理智检定的损失由 san 自动计算。")] | None = None
    san: Annotated[tuple[DiceText, DiceText], Field(description=(
        "依次填写成功与失败的理智损失骰式，每项最多128字符。程序自动完成理智检定及对应损失计算，"
        "需要时自动掷损失骰，审阅通过后统一扣除。直接采用回包结果，无需另掷 dice 或调用 modify_value。"))] | None = None
    bonus: Annotated[int, Field(strict=True, ge=0, le=2)] = 0
    penalty: Annotated[int, Field(strict=True, ge=0, le=2)] = 0
    model_config = {"json_schema_extra": _one_check_schema()}

    @model_validator(mode="after")
    def one_kind(self):
        if sum(map(bool, (self.skill, self.attribute, self.luck, self.dice, self.san))) != 1:
            raise PydanticCustomError("choose_one_check_type", "choose_one_check_type")
        return self


class RequestCheck(old.RequestCheck):
    dice: DiceText | None = None
    san: tuple[DiceText, DiceText] | None = None
    luck: StrictBool = False
    bonus: Annotated[int, Field(strict=True, ge=0, le=2)] = 0
    penalty: Annotated[int, Field(strict=True, ge=0, le=2)] = 0
    model_config = {"json_schema_extra": {"oneOf": _one_check_schema()["oneOf"]}}

    @model_validator(mode="after")
    def one_kind(self):
        if sum(map(bool, (self.skill, self.attribute, self.luck, self.dice, self.san))) != 1:
            raise PydanticCustomError("choose_one_check_type", "choose_one_check_type")
        return self


class ResourceParameters(old.ResourceParameters):
    points: Position | None = None
    model_config = {"json_schema_extra": {"allOf": [
        {"if":{"properties":{"kind":{"const":kind}}},
         "then":{"required":[field],"properties":{field:{"type":kind_type}}}}
        for kind,field,kind_type in (("magic_spend","points","integer"),("claim_reward","target","string"))]}}

    @model_validator(mode="after")
    def resource_target(self):
        if (self.kind == "magic_spend" and self.points is None) or (self.kind == "claim_reward" and self.target is None):
            raise PydanticCustomError("resource_parameters_required", "resource_parameters_required")
        return self


class MagicParameters(ResourceParameters):
    kind: Literal["magic_spend"]


STATE_FIELDS = {"move":("location",), "transfer_item":("target","destination"),
    "transfer_quantity":("target","destination","amount"), "transfer_cash":("target","to_account","amount"),
    "advance_time":("amount",), "set_condition":("subject","condition"), "update_npc":("target",),
    "grant_knowledge":("text",), "disclosure":("text",)}


class PrepareState(old.PrepareState):
    amount: Position | None = None
    until: Position | None = None
    model_config = {"json_schema_extra":{"allOf":[
        {"if":{"properties":{"kind":{"const":kind}}}, "then":{"required":list(required),"properties":{
            field: ({"type":"integer","minimum":1,"maximum":2147483647} if field=="amount" else
                    {"type":"array","minItems":1} if field=="audience" else
                    {"type":"object"} if field in ("subject","destination") else {"type":"string"})
            for field in required}}} for kind,required in STATE_FIELDS.items()] + [
                {"if":{"properties":{"kind":{"const":"set_condition"}}},"then":{"properties":{
                    "subject":{"properties":{"kind":{"enum":["character","npc"]}}}}}},
                {"if":{"properties":{"kind":{"const":"transfer_cash"}}},"then":{"properties":{
                    "target":{"pattern":r"^[a-z][a-z0-9_.-]{0,95}$"}}}},
                {"if":{"properties":{"kind":{"const":"set_condition"},"present":{"const":False}},"required":["present"]},
                 "then":{"properties":{"until":{"type":"null"}}}}]}}

    @model_validator(mode="after")
    def state_fields(self):
        if any(getattr(self,field) is None or getattr(self,field) == () for field in STATE_FIELDS.get(self.kind,())):
            raise PydanticCustomError("state_parameters_required", "state_parameters_required")
        if self.kind in ("advance_time","transfer_cash","transfer_quantity") and not 1 <= self.amount <= 2147483647:
            raise PydanticCustomError("positive_state_amount", "positive_state_amount")
        if self.kind == "transfer_cash" and re.fullmatch(r"[a-z][a-z0-9_.-]{0,95}",self.target) is None:
            raise PydanticCustomError("cash_account_reference", "cash_account_reference")
        if self.kind == "set_condition" and self.subject.kind not in ("character","npc"):
            raise PydanticCustomError("condition_subject_kind", "condition_subject_kind")
        if self.kind == "set_condition" and not self.present and self.until is not None:
            raise PydanticCustomError("removed_condition_expiry", "removed_condition_expiry")
        return self


class PrepareBasicState(PrepareState):
    kind: Literal["move", "transfer_item", "update_npc", "update_world", "grant_knowledge", "disclosure"]


class CombatParameters(old.CombatParameters):
    model_config = {"json_schema_extra": {"allOf": [{
        "if": {"required": ["kind"], "properties": {"kind": {"enum": ["combat_exchange", "cause_sanity"]}}},
        "then": {"required": ["target"], "properties": {"target": {"type": "string"}}}
    }]}}

    @model_validator(mode="after")
    def target_for_effect(self):
        if self.kind != "advance_combat_round" and self.target is None:
            raise PydanticCustomError("combat_target_required", "combat_target_required")
        return self


class ConditionSubject(Contract):
    kind: Literal["character", "npc"]
    id: RecordID


class ConditionChangeV2(ConditionChange):
    subject: ConditionSubject
    model_config = {"json_schema_extra":{"if":{"properties":{"present":{"const":False}}},
        "then":{"properties":{"until":{"type":"null"}}}}}

    @model_validator(mode="after")
    def removal_has_no_expiry(self):
        if not self.present and self.until is not None:
            raise PydanticCustomError("removed_condition_expiry", "removed_condition_expiry")
        return self

    def state_arguments(self):
        return {**super().state_arguments(), "subject": self.subject.model_dump(mode="json")}


READ_TOOLS = {
    "find_scenario": (FindScenario, "查同版目录：text筛选名称／标题，after用返回的字符串位置。仅document与text同时填写时搜索整份原文，after为整数、limit最多10。"),
    "read_scenario": (ReadScenario, "用目录read_ref读剧本原文／人物定义。它与read_record的运行记录不同。按next_start续读；当前PDF场景材料整包读取，不使用游标或field。"),
    "read_record": (ReadRecord, "读取运行记录，ref使用明确的collection/实际记录ID，如npc/npc_example。剧本目录read_ref应交给read_scenario。"),
    "runtime_history": (ReadHistory, "查已发生历史；after使用返回的非负整数分页位置。"),
    "runtime_knowledge": (ReadKnowledge, "查获准知道的内容，默认当前调查员；after使用返回的字符串分页位置。"),
    "read_investigator_value": (ReadInvestigatorValue, "只读当前调查员单项值或明确门槛。attribute用完整英文属性名，如appearance；普通检定直接用check。"),
}
ROOM_FIND = (FindRoomScenario, "查当前PDF可用资料目录；text只筛名称／标题／说明，after用返回字符串。正文用read_scenario；本房不提供document整文搜索。")
SCENE_FIND = (FindSceneScenario, "查本局场景资料目录或实体／事件定义；首包已给引用可直接read_scenario，无须先查目录。")
CHECK = (AgentCheck, "为当前行动申请确认后检定。skill、attribute、luck、dice、san只选一种。孤注一掷push=true须用技能／属性并填risk、保持required=false。")
REQUEST_CHECK = (RequestCheck, "发起明骰确认，goal说明目的，skill、attribute、luck、dice、san只选一种；玩家同意后程序自动处理，不再用恢复编号重复掷骰。")
COMBAT = (CombatParameters, "申请交锋／理智原因／轮次结算。combat_exchange和cause_sanity必须给已提供的target；advance_combat_round无需target。")


def declarations(entries, *, room=False, history_references=False, scene=False):
    return {name: ((ReadHistoryRecord, "按实际运行引用或历史F旁的H短引用回查记录；已给F可直接引用，不要求重复读取。")
                  if history_references and name == "read_record" else
                  SCENE_FIND if scene and name == "find_scenario" else
                  ROOM_FIND if room and name == "find_scenario" else READ_TOOLS.get(name, entry))
            for name, entry in entries.items()}


HINTS = {
    "source_search_cursor": "document与text同时填写时，after用非负整数；目录查询的after用返回字符串。",
    "source_search_limit": "document原文搜索的limit最多10；目录分页最多20。",
    "scenario_index_cursor": "目录查询的after须使用上次返回的字符串分页位置，首次省略。",
    "canonical_attribute_key": "attribute的key使用完整英文名：" + "、".join(ATTRIBUTE_KEYS) + "。技能用kind=skill。",
    "choose_one_check_type": "skill、attribute、luck、dice、san只选择一种；需要多项检定时分别调用。",
    "combat_target_required": "combat_exchange／cause_sanity的target必须填写本房已提供的交锋／理智原因引用。",
    "resource_parameters_required": "magic_spend必须给非负整数points；claim_reward必须给已提供的奖励策略target。",
    "state_parameters_required": "按kind填写必需字段：move需location；物品／数量转移需target和destination，付款需target和to_account，金额／数量还需amount；update_npc需target；披露／知识需text，省略audience时沿用当前调查员。",
    "positive_state_amount": "推进时间、付款和转移数量的amount必须为1至2147483647的整数。",
    "cash_account_reference": "付款target使用本房已提供的账户定义ID（小写英文开头，最多96字符），不要填写金额或人物显示名。",
    "condition_subject_kind": "条件subject.kind只支持character或npc，地点不能作为条件主体。",
    "removed_condition_expiry": "移除条件（present=false）时不填写到期时间until；到期只适用于添加条件。",
}


def argument_feedback(error, spec, *, tool, prefix=()):
    result = invalid_arguments(error, spec)
    for issue in result["issues"]:
        issue["path"] = [*prefix, *issue["path"]]
    types = {issue["type"] for issue in result["issues"]}
    hints = [HINTS[key] for key in HINTS if key in types]
    if tool == "read_record":
        hints.append("ref须使用运行类别/实际记录ID，例如npc/npc_example；目录人物资料引用交给read_scenario。field不支持通配符。")
    if tool == "find_scenario":
        hints.append("按本次公开schema选择分页模式；PDF房间只查目录，正文用read_scenario，不传document。")
    if tool == "propose_turn" and any(i["path"] == ["scene_after"] and i["type"] == "extra_forbidden" for i in result["issues"]):
        hints.append("移除最外层scene_after，保留settlement.scene_after；facts同样放在settlement内，reply和operations在最外层。")
    if "value_error" in types and tool == "check":
        hints.append("只选一种检定；push=true时需技能或属性及risk，required必须为false。")
    result["instruction"] = "本次参数未通过公开工具格式校验，操作未应用。" + ("".join(hints) or "按所列字段路径及当前工具schema修正；不要改写未涉及的事实。")
    result["validation_stage"] = "public_arguments"
    return result


def conversion_feedback():
    return {"status": "rejected", "code": "tool_contract_mismatch", "validation_stage": "internal_adapter",
            "retryable": False, "instruction": "参数已通过公开格式校验，但程序内部转换未完成，本次未应用。不要反复改写同一参数或当作剧情结果；保留已有结果并暂停该操作。"}


def read_feedback(error, *, tool):
    from src_test.domain.game.context import RoomMaterialUnavailable
    from src_test.domain.game.summary import SummaryConflict
    from .tool_feedback import read_rejection
    if isinstance(error, (InvestigatorReadRejected, RoomMaterialUnavailable)):
        return read_rejection(error)
    if isinstance(error, SummaryConflict):
        reason = error.args[0] if error.args else None
        if reason in ("unknown_memory_source_cursor", "unknown_summary_catalog_cursor"):
            field = "after_ref" if reason == "unknown_memory_source_cursor" else "after_id"
            return {"status":"rejected", "code":"memory_cursor_not_available", "instruction":
                f"{field}须使用本房上次实际返回的分页引用；首次查询省略。当前引用不可用，不改成页码或猜测ID。"}
        if reason in ("memory_source_exceeds_page_budget_use_runtime_record", "memory_tool_response_budget",
                      "summary_source_scan_budget", "summary_history_scan_budget", "summary_catalog_budget", "summary_size_budget"):
            return {"status":"rejected", "code":"memory_read_budget", "retryable":False,
                "instruction":"当前记忆读取超出有界范围。改为查询所需的已发生记录及明确字段；不要反复增加limit或把无结果当剧情事实。"}
        return {"status":"rejected", "code":"summary_not_available", "instruction":
            "本房当前没有可重建的这份派生笔记。用memory_read目录和实际发生记录重新定位，不把旧摘要当事实。"}
    if isinstance(error, ContextRecordUnavailable):
        return {"status":"rejected", "code":"runtime_record_not_available", "instruction":
            "当前房间和读取范围内没有这份可用记录。使用已经返回的运行引用；剧本定义用read_scenario。待审步骤不是历史，无结果不代表剧情事实。"}
    return {"status":"rejected", "code":"read_reference_not_available", "instruction":
        "这次读取引用或读取方式当前不可用。使用目录返回的read_ref及read_with，运行记录使用明确类别/记录ID；不要根据无结果推断剧情。"}


def budget_feedback(tool, *, room):
    if tool == "read_record":
        instruction = "这份运行记录超过单次读取预算。用field指定所需的明确字段路径，不支持星号；read_record不接受limit或分页参数。"
    elif tool == "read_scenario" and room:
        instruction = "本房场景材料整包读取，不以limit截断；当前读取超出预算。保留已给材料并暂停该读取，不反复更改游标。"
    else:
        instruction = "本次读取超出预算。仅按当前公开schema缩小limit、范围或明确字段，不添加工具未提供的分页字段。"
    return {"status":"rejected", "code":"query_budget_exceeded", "instruction":instruction}


def capability_instruction(code):
    return {
        "memory_source_ref_not_provided": "笔记sources只能使用本轮记忆来源读取实际返回的m1等短引用；先读取来源，再保存有据笔记。",
        "unsupported_rule": "所选规则或骰式不在当前规则能力范围内；使用已提供的规则操作和有效骰式，不把拒绝当检定结果。",
        "operation_outside_skill": "该操作类型不属于所选工具。按已加载Skill的实际操作名和参数schema调用，不切换到未开放能力。",
        "room_gameplay_not_enabled": "本房没有启用该扩展玩法。使用Skill回包列出的本房可用能力，不反复改变金额或时间参数。",
    }.get(code, "本次操作未应用。请核对本房当前状态、规则范围及已提供引用；参数格式通过不代表前置状态成立，不要把拒绝当剧情事实。")


def read(scope, claim, name, request):
    if name == "read_record":
        # Known H labels are resolved by the runner before public validation.
        if HISTORY_REFERENCE.fullmatch(request.ref):
            raise ContextRecordUnavailable("history reference is not in this input")
        # Public validation guarantees the prefix; no semantic ID inference.
        return old.TurnTools._read(scope, claim, name, request)
    if name == "read_scenario":
        return scope.contexts.read_scenario_ref(claim, scope.frame.binding, request.ref, start=request.start,
            limit=request.limit, after_match=request.after_match, field=request.field, contract_guidance=True)
    try:
        return old.TurnTools._read(scope, claim, name, request)
    except ContextRecordUnavailable:
        if name == "read_investigator_value":
            raise InvestigatorReadRejected("investigator_value_not_available",
                "当前调查员没有这项可读取数值。attribute使用完整英文名；普通检定直接交给check，不改走整卡读取。") from None
        raise


def skill_text(text):
    text = text.replace("`run_skill_action`", "`run_action`")
    text = text.replace("若需要加五分钟，在 `propose_turn.events` 第一项写等待事实，再放入以下操作返回的引用。",
        "若需要加五分钟，把实际等待写入 `settlement.facts`，准备操作返回的引用放进顶层 `operations`。")
    text = text.replace("`e1` 代表同一提案第一项事实。调查员移动可用事实对象的 `move_to`。",
        "`e1` 代表本轮有依据的 `settlement.facts` 所登记的事实。调查员结束位置填写 `settlement.scene_after`。")
    return text.replace("`propose_turn.events`", "`propose_turn.operations`")


def action_declarations(entries):
    result = dict(entries)
    if "combat_check" in result:
        result["combat_check"] = COMBAT
    if "prepare_condition_change" in result and result["prepare_condition_change"][0] is ConditionChange:
        result["prepare_condition_change"] = (ConditionChangeV2, result["prepare_condition_change"][1])
    if "prepare_state" in result:
        basic = result["prepare_state"][0] is old.PrepareBasicState
        result["prepare_state"] = (PrepareBasicState if basic else PrepareState, result["prepare_state"][1])
    if "resource_check" in result and result["resource_check"][0] is old.ResourceParameters:
        result["resource_check"] = (ResourceParameters, result["resource_check"][1])
    elif "resource_check" in result and result["resource_check"][0] in (old.PublicMagicCheck,old.MagicCheck):
        result["resource_check"] = (MagicParameters, result["resource_check"][1])
    return declarations(result)
