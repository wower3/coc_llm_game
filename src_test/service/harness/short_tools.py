"""Model-side tool contracts and turn-local skill scope."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, StrictBool, StringConstraints, WithJsonSchema, field_validator, model_validator

from src_test.domain.game.context import (
    ContextError, FieldPart, InvestigatorValueQuery, ModelRuntimeRecordQuery, RuntimeHistoryQuery, RuntimeKnowledgeQuery,
    ScenarioIndexQuery, SourceSearchQuery,
)
from src_test.domain.game.contracts import Contract, DefinitionID, RecordID, Text
from src_test.domain.game.director_actions import ActionRejected
from src_test.domain.game.memory import Category
from src_test.domain.game.room_state import ItemHolder
from src_test.domain.game.summary import SummaryReadQuery, SummarySave, SummarySourcesQuery

from .atomic_tools import ATOMIC_GROUPS, BASIC_ATOMIC, BasicEventTimeAdvance, EventTimeAdvance
from .director_skills import WORKFLOW_SKILLS
from .investigator_context import invoke_model_read
from .reply_text import normalize_player_reply
from .semantic_view import semantic_query_view
from .skills.memory.scripts.source_refs import bind_sources, project_source_page


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
PageSize = Annotated[int, Field(ge=1, le=20)]
Cursor = Annotated[int, Field(ge=0)]


class FindScenario(Contract):
    collection: Literal["phases", "events", "entities", "constraints", "excerpts", "sources"] = "excerpts"
    text: ShortText | None = None
    document: DefinitionID | None = None
    after: str | int | None = None
    limit: PageSize = 8


class ReadScenario(Contract):
    ref: RecordID
    start: Cursor = 0
    limit: Annotated[int, Field(ge=1, le=6000)] = 1800
    after_match: Annotated[int, Field(ge=-1)] = -1
    field: Annotated[tuple[FieldPart, ...], Field(max_length=6)] = ()


class ReadHistory(Contract):
    after: Cursor = 0
    definition: DefinitionID | None = None
    category: Category | None = None
    limit: PageSize = 8


class ReadKnowledge(Contract):
    character: RecordID | None = None
    after: RecordID | None = None
    limit: PageSize = 8


class ReadRecord(Contract):
    ref: ShortText
    field: Annotated[tuple[FieldPart, ...], Field(max_length=6)] = ()


class CheckParameters(Contract):
    goal: ShortText | None = None
    skill: DefinitionID | None = None
    attribute: DefinitionID | None = None
    luck: bool = False
    dice: ShortText | None = None
    san: Annotated[tuple[ShortText, ShortText], Field(description="依次填写成功、失败时的损失骰式。")] | None = None
    difficulty: Literal["regular", "hard", "extreme"] = "regular"
    bonus: Annotated[int, Field(ge=0, le=2)] = 0
    penalty: Annotated[int, Field(ge=0, le=2)] = 0
    opportunity: DefinitionID | None = None


class Check(CheckParameters):
    ref: DefinitionID | None = None
    confirm: bool = False
    hidden: bool = False


class RequestCheck(CheckParameters):
    goal: ShortText


class ExplainedCheck(RequestCheck):
    reason: Annotated[ShortText, Field(description="向玩家说明该行动为何需要检定，不提前宣布结果。")]
    pushed_from: Annotated[RecordID | None, Field(description="仅孤注一掷填写已读的首次失败 check_id。")] = None
    risk: Annotated[ShortText | None, Field(description="可公开的失败风险；孤注一掷必填。")] = None

    @model_validator(mode="after")
    def push_has_risk_and_skill(self):
        if self.pushed_from and (not self.risk or not (self.skill or self.attribute)):
            raise ValueError("pushed_from requires risk and a skill or attribute")
        return self


class RequiredCheck(ExplainedCheck):
    required: Annotated[StrictBool, Field(description="已实际触发且不可撤回的判定填 true，并在 reason 说明缘由。可撤回尝试填 false。")] = False

    @model_validator(mode="after")
    def push_is_a_player_choice(self):
        if self.required and self.pushed_from:
            raise ValueError("a pushed attempt must remain optional")
        return self


class AgentCheck(RequestCheck):
    reason: Annotated[ShortText, Field(description="说明当前行动为何需要检定；孤注一掷时说明继续努力的方法。")]
    push: Annotated[StrictBool, Field(description="依据历史事实和规则判断，本次为孤注一掷时填 true；不需要原检定编号。")] = False
    risk: Annotated[ShortText | None, Field(description="可公开的失败风险；孤注一掷必填。")] = None
    required: Annotated[StrictBool, Field(description="已实际触发且不可撤回的判定填 true。孤注一掷必须保持 false。")] = False

    @model_validator(mode="after")
    def pushed_attempt_has_consent_and_risk(self):
        if self.push and (not self.risk or not (self.skill or self.attribute)):
            raise ValueError("push requires risk and a skill or attribute")
        if self.push and self.required:
            raise ValueError("a pushed attempt must remain optional")
        return self


class HiddenCheck(Contract):
    rule: DefinitionID


class Event(Contract):
    kind: Category
    text: Text
    evidence: Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=12)]
    entities: Annotated[tuple[DefinitionID, ...], Field(max_length=8)] = ()
    scenario_event: Annotated[DefinitionID, Field(description="仅在确认某个已读剧本事件实际发生时填写剧本事件 ID。")] | None = None
    move_to: DefinitionID | None = None


class ProposeTurn(Contract):
    action: ShortText
    reply: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    events: Annotated[tuple[Event | DefinitionID, ...], Field(max_length=32)] = ()
    reply_from: Annotated[tuple[RecordID, ...], Field(max_length=16,
        description="多条事件时明确正文所依赖的 e1、e2 等位置；也可引用已读发生记录。")] = ()


class SettlementObservation(Contract):
    text: Text
    evidence: Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=12)]
    entities: Annotated[tuple[DefinitionID, ...], Field(max_length=8)] = ()
    scenario_event: DefinitionID | None = None


class SettlementFact(SettlementObservation):
    kind: Literal["npc_statement", "player_hypothesis", "rule_result", "world_change"]


class TurnSettlement(Contract):
    action: ShortText
    observation: Annotated[SettlementObservation | None, Field(
        description="同一次行动、相同获得条件下的连续见闻，合写为一条。")] = None
    move_to: Annotated[DefinitionID | None, Field(
        description="实际移动时填目的地 ID。程序读取当前起点，审阅通过后结算。")] = None
    move_evidence: Annotated[tuple[RecordID, ...], Field(max_length=12,
        description="移动需要独立依据，或没有主观察时，写入支持移动的原文或已发生记录。")] = ()
    operations: Annotated[tuple[SettlementFact | DefinitionID, ...], Field(max_length=30,
        description="按发生顺序填写人物说法、独立检定结果等其他事实，或已准备的操作引用。")] = ()

    @model_validator(mode="after")
    def move_has_evidence(self):
        if self.move_evidence and not self.move_to:
            raise ValueError("move_evidence requires move_to")
        if self.move_to and not self.observation and not self.move_evidence:
            raise ValueError("provide observation or move_evidence for move_to")
        return self


class SubmitTurnSettlement(Contract):
    settlement: TurnSettlement
    reply: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    reply_from: Annotated[tuple[RecordID, ...], Field(max_length=16,
        description="有多个新事实时列出正文对应的 e1、e2 等位置。观察在前，然后是独立移动依据及 operations。")] = ()


class SharedSettlementFact(Contract):
    kind: Literal["npc_statement", "player_hypothesis", "rule_result", "world_change"]
    text: Text
    entities: Annotated[tuple[DefinitionID, ...], Field(max_length=8)] = ()
    scenario_event: DefinitionID | None = None
    check_id: Annotated[RecordID | None, Field(
        description="仅当规则结果需要从本轮多项已执行检定中选择时填写。")] = None

    @model_validator(mode="after")
    def check_binding_belongs_to_rule_result(self):
        if self.check_id is not None and self.kind != "rule_result":
            raise ValueError("check_id is only valid for a rule_result operation")
        return self


class SharedTurnSettlement(Contract):
    action: ShortText
    observation: Annotated[Text | None, Field(description="同次见闻写成一段。")] = None
    scenario_event: Annotated[DefinitionID | None, Field(description="主观察对应的已读剧本事件。")] = None
    move_to: Annotated[DefinitionID | None, Field(description="实际换场时填写目的地 ID。")] = None
    operations: Annotated[tuple[SharedSettlementFact | DefinitionID, ...], Field(max_length=30)] = ()

    @model_validator(mode="after")
    def scenario_event_requires_observation(self):
        if self.scenario_event is not None and self.observation is None:
            raise ValueError("scenario_event requires an observation")
        return self


class SubmitSharedSettlement(Contract):
    settlement: SharedTurnSettlement
    reply: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    evidence: Annotated[tuple[RecordID, ...], Field(max_length=32,
        description="整份提案共用的已读摘录或历史引用。程序同时附上当轮已确认状态和检定。")] = ()


class BriefSettlement(Contract):
    facts: Annotated[Text, Field(max_length=700, description="用几句事实简述本回合发生了什么。")]
    move_to: Annotated[DefinitionID | None, Field(description="实际换场时填目的地 ID。")] = None


class SubmitBriefSettlement(Contract):
    settlement: BriefSettlement
    reply: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    evidence: Annotated[tuple[RecordID, ...], Field(max_length=32)] = ()
    operations: Annotated[tuple[DefinitionID, ...], Field(max_length=30,
        description="只填本版要执行的操作引用，按执行顺序列出。本回合已准备的操作可复用，参数有误时重新准备并替换引用，取消则省略。普通检定由程序自动绑定。")] = ()
    scenario_event: Annotated[DefinitionID | None, Field(
        description="确有已读的剧本事件发生时才填该事件 ID。")] = None


class NamedBriefSettlement(BriefSettlement):
    move_to: Annotated[str | None, Field(min_length=1, max_length=100,
        description="实际抵达另一场景时填完整中文场景名，如‘附近街区’；不填材料编号或内部ID。无换场则省略。")] = None


class SubmitNamedBriefSettlement(SubmitBriefSettlement):
    settlement: NamedBriefSettlement


class FinishedSceneSettlement(Contract):
    combat: bool = Field(default=False, strict=True, description="仅在本轮申请进入战斗时填 true。在 F 中写清已发生的动作和已判定的结果，待判定的动作写到出手为止。其余回合省略。")
    facts: Annotated[Text, Field(max_length=700, description="简述本回合实际发生的事。")]
    scene_after: Annotated[Text, Field(max_length=100,
        description="必填：这一轮结束时调查员实际所在场景的完整中文名。原地交互填当前场景；计划、回忆或远处观察不代表抵达。")]
    ending_flag: Annotated[int, Field(ge=0, le=1,
        description="仅当本轮确实到达结局（已读[ending]并对照本局实际成立）时填 1；平时省略。")] = 0


class SubmitFinishedSceneSettlement(SubmitBriefSettlement):
    settlement: FinishedSceneSettlement


class SubmitMarkdownFinishedSceneSettlement(SubmitFinishedSceneSettlement):
    reply: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000), Field(
        description="直接面向玩家的完整 Markdown 正文，以自然段落为主，可适度使用加粗、引用和列表。"
                    "不要把整篇正文包进代码围栏。")]

    @field_validator("reply")
    @classmethod
    def normalize_paragraphs(cls, value: str) -> str:
        return normalize_player_reply(value)


class RoutedSceneSettlement(FinishedSceneSettlement):
    route_ref: Annotated[RecordID | None, Field(description="跨越非邻接场景时填写本轮find_scene_route返回的路线引用；scene_after填实际抵达的路线地点。直邻移动或原地可省略。")] = None


class SubmitRoutedSceneSettlement(SubmitMarkdownFinishedSceneSettlement):
    settlement: RoutedSceneSettlement


class FindSceneRoute(Contract):
    scene_name: Annotated[Text, Field(max_length=100, description="目标的完整已登记中文场景名；不填写当前位置、材料编号或内部ID。")]


class LoadSkill(Contract):
    name: Literal["critical_progress_check", "combat_sanity", "resources", "memory", "investigator_value"]


class LoadPackagedSkill(Contract):
    name: Annotated[DefinitionID, Field(description="填写 references.skills 中的 Skill 名称。")]


class Skill(Contract):
    name: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64),
                    Field(description="填写可用 Skill 目录中的准确名称。")]


class ReadSkillReference(LoadPackagedSkill):
    ref: Annotated[ShortText, Field(description="已加载 Skill 正文指向的 references/ 文件。")]


class SkillReference(Skill):
    ref: Annotated[ShortText, Field(description="已加载 Skill 正文链接的 references/ 路径。")]


class LoadSkillMaterial(LoadPackagedSkill):
    ref: Annotated[ShortText, Field(description="读取已加载 Skill 正文明确链接的参考资料时填写。")] | None = None


class RunSkillAction(Contract):
    action: Annotated[DefinitionID, Field(description="已加载 Skill 给出的程序操作名。")]
    arguments: Annotated[dict[str, JsonValue], WithJsonSchema({"type": "object"}),
                         Field(description="按该 Skill 的调用说明填写操作参数。")]


class RunScript(Contract):
    script: Annotated[DefinitionID, Field(description="已加载 Skill 给出的脚本名。")]
    arguments: Annotated[dict[str, JsonValue], WithJsonSchema({"type": "object"}),
                         Field(description="按该 Skill 的调用说明填写脚本参数。")]


class CombatParameters(Contract):
    kind: Literal["combat_exchange", "cause_sanity", "advance_combat_round"]
    goal: ShortText
    target: DefinitionID | None = None
    initiator: Literal["investigator", "npc"] = "investigator"
    attack: Literal["fist", "claw", "firearm"] = "fist"
    response: Literal["dodge", "fight_back", "cover", "none"] = "none"


class AdvancedCheck(CombatParameters):
    confirm: bool = False
    hidden: bool = False


class ResourceParameters(Contract):
    kind: Literal["magic_spend", "claim_reward"]
    goal: ShortText
    target: DefinitionID | None = None
    points: Cursor | None = None


class ResourceCheck(ResourceParameters):
    confirm: bool = False
    hidden: bool = False


class MagicCheck(ResourceCheck):
    kind: Literal["magic_spend"]


class PublicMagicCheck(ResourceParameters):
    kind: Literal["magic_spend"]


class PrepareProgress(Contract):
    phase: DefinitionID
    reason: Text
    evidence: Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=12)]
    correct_drift: bool = False
    open_questions: Annotated[tuple[ShortText, ...], Field(max_length=8)] = ()


class PrepareState(Contract):
    kind: Literal["move", "transfer_item", "transfer_quantity", "transfer_cash", "advance_time",
                  "set_condition", "update_npc", "update_world", "grant_knowledge", "disclosure"]
    evidence: Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=12)]
    location: DefinitionID | None = None
    subject: ItemHolder | None = None
    target: RecordID | None = None
    amount: Cursor | None = None
    destination: ItemHolder | None = None
    to_account: DefinitionID | None = None
    condition: DefinitionID | None = None
    present: bool = True
    until: Cursor | None = None
    conditions: tuple[Text, ...] | None = None
    variables: dict[DefinitionID, JsonValue] | None = None
    audience: Annotated[tuple[RecordID, ...], Field(max_length=8)] = ()
    text: Text | None = None
    alias: DefinitionID | None = None


class PrepareBasicState(PrepareState):
    kind: Literal["move", "transfer_item", "update_npc", "update_world", "grant_knowledge", "disclosure"]


class ReadInvestigatorValue(Contract):
    kind: Literal["skill", "attribute"]
    key: DefinitionID
    minimum: Cursor | None = None


INVESTIGATOR_VALUE_TOOL = {
    "read_investigator_value": (ReadInvestigatorValue,
        "仅在回答明确的单项数值问题或核对剧本明示的门槛时，读取当前调查员的一项技能或属性。"
        "传 minimum 时只返回是否达到门槛。普通检定直接用 check。"),
}


class MemoryNote(Contract):
    note: Text
    sources: Annotated[tuple[DefinitionID, ...], Field(min_length=1, max_length=6)]


class SaveMemoryNotes(Contract):
    items: Annotated[tuple[MemoryNote, ...], Field(min_length=1, max_length=8)]


BASE = {
    "find_scenario": (FindScenario, "找同版剧本资料。按 collection 浏览或筛选；指定 document 与 text 可定位原文。"),
    "read_scenario": (ReadScenario, "按资料引用读同版正文。可用原文来源 ID、background、keeper:序号，按 start 续读。"),
    "runtime_history": (ReadHistory, "查已发生历史。after 是结果返回的分页位置。"),
    "runtime_knowledge": (ReadKnowledge, "查调查员获准知道什么。默认当前角色。"),
    "read_record": (ReadRecord, "读一条实际记录。ref 用现有 ID 或 collection/ID，例如 npc/guardian；角色状态在情境中。"),
    "check": (Check, "选 skill、attribute、luck、dice、san 之一并说明 goal。需玩家确认时用 confirm；已同意后只传 ref。"),
    "propose_turn": (ProposeTurn, "提交本轮行动、拟发生事实和玩家正文，调用成功后直接送审。events 可含已准备操作引用。"),
    "load_skill": (LoadSkill, "按需读取主持指南及相关程序操作。"),
}
EXTRA = {
    "critical_progress_check": {
        "prepare_progress": (PrepareProgress, "根据新事实准备阶段调整。证据可引用提案前面的 e1、e2 等事实。"),
    },
    "combat_sanity": {
        "combat_check": (AdvancedCheck, "执行已配置的交锋、战斗轮或理智原因。target 是交锋或理智原因 ID。"),
    },
    "resources": {
        "resource_check": (ResourceCheck, "执行魔法值消耗或已配置的奖励。"),
        "prepare_state": (PrepareState, "准备状态操作、单独授予知识或指定受众，返回待审操作引用。"),
    },
    "memory": {
        "memory_sources": (SummarySourcesQuery, "读已提交的可整理来源。"),
        "memory_save": (SummarySave, "保存附来源的派生摘要。"),
        "memory_read": (SummaryReadQuery, "查派生摘要及其来源。"),
    },
    "investigator_value": {
        "read_investigator_value": (ReadInvestigatorValue, "仅为明确问题读取当前调查员的一项数值，传 minimum 可只核对达标。"),
    },
}

SKILL_GUIDANCE = {
    "combat_sanity": "先确认实际威胁、行动与玩家反应，再按房间已经配置的交锋或理智原因调用规则。区分检定通过和攻击命中。使用真实结果记录后果并送审。",
    "resources": "操作要对应本轮真实意图和证据。先记实际交互，再用同一提案执行物品、时间、金钱或条件变化。多角色披露须明确各自可知范围。脚本读取前值。",
    "memory": "只整理有据的实际记录和已批准知识，保留人物说法、玩家猜测和受众范围。派生摘要不作为世界变化或阶段推进的直接证据。",
    "investigator_value": "只为明确的单项问题或模组规定门槛读数。普通检定直接调用 check。",
}

LIMITED_RESOURCE_TOOLS = {
    "resource_check": (MagicCheck, "执行魔法值消耗。"),
    "prepare_state": (PrepareBasicState, "准备房间基础状态或受众操作，返回待审引用。"),
}

MATERIAL_BASE = {
    **BASE,
    "find_scenario": (FindScenario, "查目录时按名称、标题或索引筛选。查原文正文时同时传 document 和 text。目录和搜索结果只供定位。"),
    "read_scenario": (ReadScenario, "按引用读同版正文。evidence 列出可引用摘录；文档 ID 供读取或搜索。按 next_start 续读。"),
}
MATERIAL_EXTRA = {**EXTRA, "memory": {
    **EXTRA["memory"],
    "memory_save": (SaveMemoryNotes, "保存派生笔记。sources 只填本轮 memory_sources 给出的短引用。"),
}}
CONFIRM_BASE = {**MATERIAL_BASE,
    "check": (RequestCheck, "发起一项明骰确认。玩家同意后程序掷骰并返回结果；不需要再调用此工具。"),
}
WORKFLOW_BASE = {**CONFIRM_BASE, "load_skill": (LoadSkill, "按当前任务读取对应的主持流程指引。")}
PACKAGED_BASE = {**WORKFLOW_BASE, "load_skill": (LoadPackagedSkill, "按名称读取对应主持 Skill 的 SKILL.md 正文。")}
SKILL_REFERENCE = {"read_skill_reference": (ReadSkillReference, "按需读取已加载 Skill 正文中链接的参考资料。")}
HIDDEN_TOOL = {"hidden_check": (HiddenCheck, "只按本房间已审核的暗骰条目执行，传该条目引用。")}
CONFIRM_EXTRA = {
    **MATERIAL_EXTRA,
    "combat_sanity": {"combat_check": (CombatParameters, "启动交锋、战斗轮或理智影响。程序逐项请求明骰确认并自动处理必然的数值骰。")},
    "resources": {**MATERIAL_EXTRA["resources"],
        "resource_check": (ResourceParameters, "执行魔法值消耗或已配置的奖励。")},
}
ATOMIC_EXTRA = {name: group for name, group in CONFIRM_EXTRA.items() if name != "resources"} | ATOMIC_GROUPS
STABLE_BASE = {**PACKAGED_BASE,
    "load_skill": (LoadSkillMaterial, "读取主持 Skill。给 ref 时读取已加载 Skill 链接的参考资料。"),
    "run_skill_action": (RunSkillAction, "执行已加载 Skill 中的一项程序操作。按 Skill 的调用说明填写。"),
}
SCRIPT_TOOL = {"run_script": (RunScript, "调用已加载 Skill 中注册的脚本。按 Skill 的调用说明填写。")}
DSH_SKILL_BASE = {name: entry for name, entry in STABLE_BASE.items() if name not in ("load_skill", "run_skill_action")} | {
    "skill": (Skill, "按准确名称加载 Skill 的完整主持指引。"),
    "read_skill_reference": (SkillReference, "读取已加载 Skill 正文链接的参考资料。"),
    "run_action": (RunSkillAction, "执行已加载主持指引中的一项游戏操作。"),
    **SCRIPT_TOOL,
}
SEPARATE_PROMPT_BASE = {**DSH_SKILL_BASE,
    "check": (RequestCheck, "发起明骰确认。说明 goal 并从 skill、attribute、luck、dice、san 中选择一种。"
                            "程序返回实际计算或取消。"),
    "propose_turn": (ProposeTurn, "提交 action 和待审 reply。events 按发生顺序填写拟记录的事实与已准备的操作引用。"
                                  "依据使用已读摘录、发生记录、实际检定引用，或用 e1、e2 引用提案中在前的事实。"
                                  "纯复述且无新增事实和检定时，只需 action 和 reply。"),
}
SETTLEMENT_PROMPT_BASE = {**SEPARATE_PROMPT_BASE,
    "propose_turn": (SubmitTurnSettlement, "提交一个 settlement 和一份完整 reply。"
        "发动调查时可填写一条 observation，实际换场在 settlement.move_to 填目的地。"
        "独立取得的事实或脚本操作引用放在 operations。"),
}
SHARED_SETTLEMENT_PROMPT_BASE = {**SETTLEMENT_PROMPT_BASE,
    "propose_turn": (SubmitSharedSettlement, "提交一份 settlement、一份完整 reply 和一份可选的共享 evidence。"
        "换场写 move_to，独立事实或预备操作写 operations。"),
}
BRIEF_SETTLEMENT_TOOL = {"propose_turn": (SubmitBriefSettlement,
    "提交本轮事实简述和可选的换场目的地，以及独立的完整玩家正文。")}
NAMED_SETTLEMENT_TOOL = {"propose_turn": (SubmitNamedBriefSettlement,
    "提交本轮事实简述和完整玩家正文；实际换场时move_to填中文场景名，程序映射并保存位置。")}
FINISHED_SCENE_TOOL = {"propose_turn": (SubmitFinishedSceneSettlement,
    "提交本轮事实、必填的中文结束场景scene_after及完整玩家正文；程序据当前位置生成是否移动。")}
MARKDOWN_FINISHED_SCENE_TOOL = {"propose_turn": (SubmitMarkdownFinishedSceneSettlement,
    FINISHED_SCENE_TOOL["propose_turn"][1])}
ROUTED_SCENE_TOOLS = {
    "propose_turn": (SubmitRoutedSceneSettlement, "提交本轮事实、实际结束场景和完整Markdown正文；跨越移动附本轮已查询的route_ref，程序按实际路线前缀生成移动并送审。"),
    "find_scene_route": (FindSceneRoute, "邻接场景中没有语义对应的目的地时，按可跨越访问场景名查询路径和每段离开、进入及行程要求。中间场景须已访问；查询不移动、不授予许可，也不代替读取场景材料。"),
}
EXPLAINED_CHECK_TOOL = {"check": (ExplainedCheck,
    "为玩家已选择的具体行动申请明骰确认，说明 goal 和 reason。孤注一掷另填 pushed_from 与 risk。"
    "玩家同意后程序掷骰，拒绝则不执行本次检定。")}
REQUIRED_CHECK_TOOL = {"check": (RequiredCheck,
    "申请玩家点击掷骰，说明 goal 和 reason。已实际触发的必需判定填 required=true；"
    "可撤回尝试保留取消。孤注一掷另填 pushed_from 与 risk，不能设为强制。")}
AGENT_CHECK_TOOL = {"check": (AgentCheck,
    "为当前行动申请玩家确认后掷骰。根据历史事实与规则判断是否孤注一掷，填 push=true 并说明 reason、risk。"
    "已触发且不可撤回的后果填 required=true；孤注一掷和可撤回尝试允许取消。")}
SKILL_CATALOG_REMINDER = (
    "<system-reminder>\n以下主持指引可按需读取。\n{catalog}\n"
    "当情境符合某项指引时，用 skill 传准确名称。收到正文后按指引判断，沿用已读指引。"
    "执行时使用回包列出的本房间可用能力。\n</system-reminder>"
)
TIME_ACTIONS = {
    True: (EventTimeAdvance, "按一次实际发生的事件推进游戏时钟。"),
    False: (BasicEventTimeAdvance, "按一次实际发生的事件记录经过的游戏分钟。"),
}


def _remove_titles(value):
    if isinstance(value, dict):
        return {key: ({name: _remove_titles(schema) for name, schema in item.items()}
                      if key in ("properties", "$defs") else _remove_titles(item))
                for key, item in value.items() if key != "title"}
    if isinstance(value, list):
        return [_remove_titles(item) for item in value]
    return value


def bound_fields(name, model):
    """Program-owned fields, shared by provider schema and validated tool input."""
    if name == "propose_turn":
        return {"evidence": []}
    if name == "prepare_time_advance" and "source_event" in model.model_fields:
        return {"source_event": "e1"}
    if (name.startswith("prepare_") or name == "modify_value") and "evidence" in model.model_fields:
        return {"evidence": ["e1"]}
    return {}


def specs(entries, *, auto_bind=False):
    tools = []
    for name, (model, description) in entries.items():
        schema = _remove_titles(model.model_json_schema())
        for field in bound_fields(name, model) if auto_bind else ():
            schema["properties"].pop(field, None)
            if field in schema.get("required", ()):
                schema["required"].remove(field)
        tools.append({"name": name, "description": description, "parameters": schema})
    return tuple(tools)


class TurnTools:
    def __init__(self, frame, contexts, progress_skill, *, material=False, confirm=False, workflow=False, packages=None,
                 atomic=False, stable=False, scripts=None, dsh_skills=False, all_skills=False,
                 separate_prompt=False, single_reply=False, single_settlement=False, shared_settlement=False,
                 contracts_v2=False, finished_scene=False, history_references=False):
        self.frame, self.contexts, self.progress_skill = frame, contexts, progress_skill
        self.material = material
        self.confirm = confirm
        self.workflow = workflow
        self.packages = packages
        self.atomic, self.stable = atomic, stable
        self.scripts = scripts
        self.dsh_skills = dsh_skills
        self.all_skills = all_skills
        self.separate_prompt = separate_prompt
        self.single_reply = single_reply
        self.single_settlement = single_settlement
        self.shared_settlement = shared_settlement
        self.contracts_v2 = contracts_v2
        self.finished_scene = finished_scene
        self.extra = CONFIRM_EXTRA if confirm else MATERIAL_EXTRA if material else EXTRA
        if atomic:
            self.extra = ATOMIC_EXTRA
        self.gameplay = frame.data["runtime_confirmed"].get("gameplay_capabilities", {})
        registered = set(EXTRA if packages is None else packages)
        self.operation_skills = registered.copy()
        if not progress_skill:
            self.operation_skills.discard("critical_progress_check")
        if "encounter_record_id" not in self.gameplay:
            self.operation_skills.discard("combat_sanity")
        if not any(tool["name"] == "memory_save" for tool in contexts.tool_specs()):
            self.operation_skills.discard("memory")
        self.available = registered if all_skills else self.operation_skills
        if dsh_skills:
            base = SEPARATE_PROMPT_BASE if separate_prompt else DSH_SKILL_BASE
        elif stable:
            base = STABLE_BASE
        elif packages is not None:
            base = PACKAGED_BASE
        else:
            base = WORKFLOW_BASE if workflow else CONFIRM_BASE if confirm else MATERIAL_BASE if material else BASE
        if single_settlement:
            base = SHARED_SETTLEMENT_PROMPT_BASE if shared_settlement else SETTLEMENT_PROMPT_BASE
        self.active = dict(base)
        if contracts_v2:
            from .tool_contracts import declarations
            self.active = declarations(self.active, room=frame.data.get("tool_contract_mode") == "room_materials",
                                       history_references=history_references,scene=bool(frame.data.get("scene_mode")))
        if scripts is not None and not dsh_skills:
            self.active.update(SCRIPT_TOOL)
        if confirm and frame.data.get("authorized_hidden_checks"):
            self.active.update(HIDDEN_TOOL)
        self.prepared = {}
        self.loaded = set()
        self.skill_actions = {}
        self.memory_sources = {}
        self.memory_refs = {}

    def skill_index(self):
        names = sorted(self.available)
        if self.packages is not None:
            return [f"{self.packages[key]['name']}｜{self.packages[key]['description']}" for key in names]
        if self.workflow:
            return [f"{name}｜{WORKFLOW_SKILLS[name][0]}" for name in names]
        return names

    def skill_catalog(self):
        packages = (self.packages[key] for key in sorted(self.available))
        rows = [f"- {package['name']}：{package['description'][:500]}"
                for package in packages]
        if not rows:
            return None
        catalog = "\n".join(("<available_skills>", *rows, "</available_skills>"))
        return SKILL_CATALOG_REMINDER.format(catalog=catalog) if self.separate_prompt else catalog

    def _skill_tool_declarations(self, name):
        if name not in self.operation_skills:
            return {}
        enabled = dict(self.extra.get(name, {}))
        if self.atomic:
            if not self.gameplay:
                enabled.pop("prepare_payment", None)
                enabled.update({tool: spec for tool, spec in BASIC_ATOMIC.items() if tool in enabled})
            if not self.gameplay.get("reward_policies"):
                enabled.pop("claim_reward", None)
            if self.stable and "prepare_time_advance" in enabled:
                enabled["prepare_time_advance"] = TIME_ACTIONS[bool(self.gameplay)]
            if self.scripts is not None:
                for action in self.scripts.replaced_actions(name):
                    enabled.pop(action, None)
            return enabled
        if name == "resources":
            if not self.gameplay:
                enabled["prepare_state"] = LIMITED_RESOURCE_TOOLS["prepare_state"]
            if not self.gameplay.get("reward_policies"):
                enabled["resource_check"] = ((PublicMagicCheck, "执行魔法值消耗。") if self.confirm
                                             else LIMITED_RESOURCE_TOOLS["resource_check"])
        return enabled

    def _skill_instructions(self, name):
        if self.packages is not None:
            return self.packages[name]["instructions"]
        if self.workflow:
            return WORKFLOW_SKILLS[name][1]
        if name == "critical_progress_check":
            instructions = (self.progress_skill.replace("scenario_definition", "read_scenario")
                            .replace("scenario_excerpt", "read_scenario").replace("runtime_record", "read_record"))
            return instructions + "\n用 prepare_progress 提交目标阶段、理由及依据，再把返回引用放进 propose_turn。"
        return SKILL_GUIDANCE[name]

    def load(self, request):
        name = request.name.replace("-", "_") if self.packages is not None else request.name
        if self.stable and not self.dsh_skills and request.ref is not None:
            return self.skill_reference(request)
        if name not in self.available:
            raise ActionRejected("skill_unavailable_in_this_room")
        instructions = self._skill_instructions(name)
        enabled = self._skill_tool_declarations(name)
        if self.contracts_v2:
            from .tool_contracts import action_declarations, skill_text
            enabled = action_declarations(enabled)
            if self.finished_scene:
                instructions = skill_text(instructions)
        self.loaded.add(name)
        if self.stable:
            self.skill_actions.update(enabled)
            scripts = self.scripts.names(name) if self.scripts is not None and name in self.operation_skills else ()
            if self.dsh_skills:
                return self._dsh_skill_content(name, instructions, enabled, scripts)
            result = {"instructions": instructions, "available_actions": list(enabled)}
            if scripts:
                result["available_scripts"] = scripts
            return result
        self.active.update(enabled)
        if self.packages is not None and self.packages[name]["references"]:
            self.active.update(SKILL_REFERENCE)
        if self.material:
            return {"instructions": instructions}
        return {"skill": name, "instructions": instructions, "tools": list(enabled)}

    def _dsh_skill_content(self, name, instructions, actions, scripts):
        package = self.packages[name]
        resources = []
        if package["references"]:
            resources.append("可按需用 read_skill_reference 读取正文链接的资料：" + "、".join(package["references"]))
        if actions:
            resources.append("本房间可通过 run_action 执行：" + "、".join(actions))
        if scripts:
            resources.append("本房间可通过 run_script 执行：" + "、".join(scripts))
        if self.contracts_v2:
            import json
            if actions:
                resources.append("run_action的arguments必须匹配所选操作；本房实际参数schema：\n" +
                    json.dumps({tool["name"]: tool["parameters"] for tool in specs(actions, auto_bind=getattr(self, "auto_bind", False))}, ensure_ascii=False))
            if scripts:
                resources.append("run_script的arguments参数schema：\n" + json.dumps({
                    script: self.scripts.entries[script][0].arguments.model_json_schema() for script in scripts}, ensure_ascii=False))
            if self.finished_scene:
                resources.append("提案事实写settlement.facts，结束场景写settlement.scene_after；操作引用放顶层operations，完整玩家正文放reply。")
        if self.all_skills and not (actions or scripts):
            resources.append("本房间当前没有这项 Skill 的专用操作。可按指引使用适用的常驻工具。")
        text = "\n".join((f'<skill_content name="{package["name"]}">', "<skill_resources>", *resources,
                          "</skill_resources>", "<skill_instructions>", instructions,
                          "</skill_instructions>", "</skill_content>"))
        return {"content": text}

    def skill_reference(self, request):
        name = request.name.replace("-", "_")
        if self.packages is None or name not in self.loaded or request.ref not in self.packages[name]["references"]:
            raise ActionRejected("skill_reference_not_available")
        text = self.packages[name]["references"][request.ref]
        if self.contracts_v2 and self.finished_scene:
            from .tool_contracts import skill_text
            text = skill_text(text)
        return {"text": text}

    def memory_source_view(self, data, *, describe_audience=None):
        return project_source_page(data, self.memory_refs, self.memory_sources,
                                   describe_audience=describe_audience)

    def read(self, claim, name, request):
        if getattr(self, "contracts_v2", False):
            from .tool_contracts import read
            return read(self, claim, name, request)
        return self._read(claim, name, request)

    def _read(self, claim, name, request):
        c, binding = self.contexts, self.frame.binding
        if name == "find_scenario":
            if request.document and request.text:
                q = SourceSearchQuery(document_id=request.document, text=request.text,
                                      start=request.after or 0, limit=request.limit)
                return c.query(claim, binding, q)
            q = ScenarioIndexQuery(collection=request.collection, after_id=request.after or "", limit=request.limit)
            return c.find_scenario(claim, binding, q, request.text, request.document)
        if name == "read_scenario":
            return c.read_scenario_ref(claim, binding, request.ref, start=request.start,
                                       limit=request.limit, after_match=request.after_match, field=request.field)
        if name == "runtime_history":
            return c.query(claim, binding, RuntimeHistoryQuery(after_sequence=request.after,
                definition_id=request.definition, category=request.category, limit=request.limit))
        if name == "runtime_knowledge":
            return c.query(claim, binding, RuntimeKnowledgeQuery(character_id=request.character,
                after_id=request.after or "", limit=request.limit))
        if name == "read_investigator_value":
            return c.investigator_value(claim, binding, InvestigatorValueQuery(collection="investigator_value",
                field_kind=request.kind, key=request.key, minimum=request.minimum))
        if name == "read_record":
            collection, sep, key = request.ref.partition("/")
            if not sep:
                collection, key = next(((kind, request.ref) for kind in ("check", "occurrence", "knowledge", "confirmation")
                                        if request.ref.startswith(kind + "-")), ("", request.ref))
            q = ModelRuntimeRecordQuery(collection=collection, record_id=key, field_path=request.field)
            return invoke_model_read(c, claim, binding, "runtime_record", q.model_dump(mode="json"),
                                     scoped=True, protect=True)
        if name in ("memory_sources", "memory_save", "memory_read"):
            args = request.model_dump(mode="json")
            if name == "memory_save" and self.material:
                bind_sources(args["items"], self.memory_sources)
            return c.invoke(claim, binding, name, args)
        raise ContextError("unknown compact read")


def short_read_result(result):
    view = semantic_query_view(result)["data"]
    if result.kind == "source_search":
        view = {"document": view["document_id"], "matches": view["matches"],
                **({"next_start": view["next_start"]} if "next_start" in view else {})}
    if result.kind == "source_range":
        view["evidence"] = result.data["read_excerpt_ids"]
    return view
