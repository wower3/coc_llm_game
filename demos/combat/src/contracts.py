"""The demo owns its API and native model-tool contracts."""
from typing import Annotated, Literal, Union
from pathlib import Path
import json
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

RELEASE = json.loads((Path(__file__).resolve().parents[1] / "package.json").read_text(encoding="utf-8"))["version"]
VERSION = "combat-demo-" + RELEASE
MAX_CALLS = 24
MAX_OUTPUT_TOKENS = 32768
TIMEOUT_SECONDS = 360

class DemoError(Exception):
    def __init__(self, message, status=409):
        self.message, self.status = message, status

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

Ref = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

class Modifier(Strict):
    kind: Literal["bonus_die", "penalty_die"]
    count: Annotated[int, Field(ge=1, le=2)]

class Circumstance(Strict):
    reason: Text
    modifier: Modifier
    applies_to: Literal["acting_character_check", "opposing_character_check"]
    scope: Literal["this_check"]

class Attack(Strict):
    action_type: Literal["melee_attack"]
    actor_ref: Ref
    target_ref: Ref
    weapon_ref: Annotated[Ref, Field(description="使用weapons目录的库存引用键，选实际持有且supported=true的武器；profile_ref是原型不能代替库存引用。程序绑定人物skills与DB，不接受自填目标/伤害。")]
    circumstances: Annotated[list[Circumstance], Field(max_length=6)] = []

class Dodge(Strict):
    action_type: Literal["dodge"]
    respond_to: Ref
    circumstances: Annotated[list[Circumstance], Field(max_length=6)] = []

class YieldResponse(Strict):
    action_type: Literal["yield"]
    respond_to: Ref

class FightBack(Strict):
    action_type: Literal["fight_back"]
    respond_to: Ref
    weapon_ref: Annotated[Ref, Field(description="反击实际使用的已持有武器；按该武器专长检定，反击成功只造成普通伤害。")]
    circumstances: Annotated[list[Circumstance], Field(max_length=6)] = []

class Pass(Strict):
    action_type: Literal["pass"]
    actor_ref: Ref

class ItemAction(Strict):
    action_type: Literal["take_item", "drop_item"]
    actor_ref: Ref
    item_ref: Ref
    reason: Text

class AcquireItem(Strict):
    action_type: Literal["acquire_item"]
    actor_ref: Ref
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    weapon_type: Annotated[Text | None, Field(description="普通物件填null；用作武器时填可信weapon_types的原型ID、规范名称或已有别名，程序核定技能/伤害。规则类型不证明现场存在物品。无需预置物件ID，不自填数值。")]
    reason: Annotated[Text, Field(description="结合场景和玩家明确行动说明该物件为何存在且可取得。已持有/已登记的同一物件用equip_weapon/take_item，不重复创造。")]

class EquipWeapon(Strict):
    action_type: Literal["equip_weapon"]
    actor_ref: Ref
    weapon_ref: Annotated[Ref, Field(description="切换为该角色已持有的武器库存引用；已登记的掉落物用take_item取回，新物品用acquire_item取得；不能直接装备他人的武器。")]
    reason: Text

def alternatives(*branches):
    """Expose cross-field checks to the model as well as local validators."""
    return {"anyOf":[{"properties":fields, **({"required":required} if required else {})}
                     for fields,required in branches]}

_NULL={"type":"null"}
_STRING={"type":"string"}

class NarrativeAction(Strict):
    action_type: Literal["narrative_action"]
    actor_ref: Ref
    description: Annotated[Text, Field(description="玩家明确选择或NPC实际执行的场景内行动，如退后/接近/绕位/掩护。由导演判断可行性和成本，不指定坐标或自动改变HP/装备；有不确定性用general_check。")]
    uses_action: bool

class CheckModifier(Strict):
    reason: Annotated[Text, Field(description="向玩家说明当前可观察的修正依据。")]
    modifier: Modifier

class GeneralCheck(Strict):
    action_type: Literal["general_check"]
    actor_ref: Ref
    statistic: Annotated[Ref, Field(description="人物概况skills列表中的技能键，或attribute_keys列表中的属性键。这里只提供可用键，真实数值与目标由程序读取，不能自填或用别的技能代替。")]
    difficulty: Literal["regular", "hard", "extreme"]
    reason: Text
    uses_action: bool
    modifiers: Annotated[list[CheckModifier], Field(max_length=6)] = []
    success_description: Text
    failure_description: Text

class Detail(Strict):
    action_type: Literal["establish_detail"]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    description: Text

class DamageAmount(Strict):
    model_config=ConfigDict(json_schema_extra=alternatives(
        ({"dice":_STRING,"fixed":_NULL},["dice"]),
        ({"fixed":{"type":"integer"},"dice":_NULL},["fixed"])))
    dice: Annotated[Name | None, Field(description="实际伤害骰公式，与fixed二选一。")] = None
    fixed: Annotated[int | None, Field(ge=0, le=100000, description="明确固定伤害，与dice二选一。")] = None

    @model_validator(mode="after")
    def one_amount(self):
        if (self.dice is None) == (self.fixed is None):
            raise ValueError("dice与fixed必须且只能填写一个。")
        return self

class CountDuration(Strict):
    kind: Literal["occurrences"]
    count: Annotated[int, Field(ge=1, le=20, description="后续剩余触发次数。仅修改描述/伤害时保留已消费进度。")]

class ChangedDuration(Strict):
    kind: Literal["until_changed"]

class RoundSchedule(Strict):
    trigger: Literal["round_end"] = "round_end"
    after_rounds: Annotated[int,Field(ge=1,description="首次触发经过的轮末数，1 为本轮末。")] = 1
    interval_rounds: Annotated[int,Field(ge=1,description="重复触发间隔的轮数。")] = 1

class PeriodicDamage(RoundSchedule):
    kind: Literal["ongoing_damage"]
    target_ref: Ref
    description: Text
    amount: DamageAmount
    duration: Annotated[Union[CountDuration, ChangedDuration], Field(discriminator="kind")]

class Reminder(RoundSchedule):
    kind: Literal["reminder"]
    description: Annotated[Text,Field(description="到期送给导演的事项，写明约定、条件和届时需处理的变化。")]
    duration: Annotated[Union[CountDuration, ChangedDuration], Field(discriminator="kind",
        description="默认只提醒一次。重复提醒指定次数或持续至取消。")] = CountDuration(kind="occurrences",count=1)

ScheduleDefinition = Annotated[Union[PeriodicDamage, Reminder], Field(discriminator="kind")]

class DamageConsequence(Strict):
    kind: Literal["damage"]
    target_ref: Ref
    source_actor_ref: Ref | None = None
    amount: DamageAmount
    reason: Text

class EffectConsequence(Strict):
    kind: Literal["effect"]
    definition: ScheduleDefinition
    reason: Text

class ParticipationConsequence(Strict):
    kind: Literal["participation"]
    actor_ref: Ref
    can_participate: bool
    reason: Text

class AcquireItemConsequence(Strict):
    kind: Literal["acquire_item"]
    actor_ref: Annotated[Ref, Field(description="实际取得物品的接收人编号。")]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40),
                    Field(description="场景中可信存在但尚未登记的物件名称。已登记的物件用 take_item。")]
    weapon_type: Name | None = Field(default=None,description="普通物件省略。需要绑定装备类型时填规范名称。")
    reason: Annotated[Text, Field(description="取得这件物品的场景依据。")]

class TakeItemConsequence(Strict):
    kind: Literal["take_item"]
    actor_ref: Annotated[Ref, Field(description="成功后接收物品的人物编号。")]
    item_name: Annotated[Name, Field(description="已登记物品的名称。重名时使用该持有人名下的完整标签。")]
    from_holder: Annotated[Ref | None, Field(description="当前持有人编号，无人持有填 null。")]

class DisarmConsequence(Strict):
    kind: Literal["drop_weapon"]
    actor_ref: Ref
    weapon_name: Annotated[Name, Field(description="实际持有的武器名称。缴械成功后放下该武器，人物改用徒手。")]
    reason: Text

Consequence = Annotated[Union[DamageConsequence, EffectConsequence, ParticipationConsequence,
    DisarmConsequence, TakeItemConsequence, AcquireItemConsequence], Field(discriminator="kind")]

class SuccessPlan(Strict):
    description: Annotated[Text, Field(description="战技胜出后发生的变化。仅改变站位、掩护等叙事事实时，写明结果即可。")]
    consequences: Annotated[list[Consequence], Field(max_length=8)] = []

class Maneuver(Strict):
    action_type: Literal["combat_maneuver"]
    actor_ref: Ref
    target_ref: Ref
    goal: Text
    circumstances: Annotated[list[Circumstance], Field(max_length=6)] = []
    on_success: SuccessPlan

class SpecialDamage(Strict):
    action_type: Literal["combat_damage"]
    target_ref: Ref
    source_actor_ref: Ref | None = None
    amount: DamageAmount
    reason: Text

class ScheduleAction(Strict):
    action_type: Literal["combat_schedule"]
    operation: Literal["add", "update", "end"]
    schedule_ref: Ref | None = None
    definition: ScheduleDefinition | None = None
    reason: Text

    @model_validator(mode="after")
    def operation_fields(self):
        if self.operation == "add":
            if self.definition is None or self.schedule_ref is not None:
                raise ValueError("add填写definition，schedule_ref由程序返回。")
        elif self.schedule_ref is None or (self.operation == "update") != (self.definition is not None):
            raise ValueError("update填写schedule_ref和definition；end仅填写schedule_ref和reason。")
        return self

class ParticipationAction(Strict):
    action_type: Literal["combat_participation"]
    actor_ref: Ref
    can_participate: Annotated[bool, Field(description="true参与本场战斗，false暂停安排其行动与回应。")]
    reason: Annotated[Text, Field(description="本次参战状态判断的实际理由。原因和恢复时机由导演结合事实判断。")]

class FirstAid(Strict):
    action_type: Literal["first_aid"]
    actor_ref: Ref
    target_ref: Ref

Action = Annotated[Union[Attack, Dodge, FightBack, YieldResponse, Pass, ItemAction, AcquireItem, EquipWeapon, NarrativeAction,
    GeneralCheck, Detail, FirstAid, Maneuver, SpecialDamage,
    ScheduleAction, ParticipationAction], Field(discriminator="action_type")]

class Propose(Strict):
    action: Action

class CheckRequest(Strict):
    actor_ref: Ref
    statistic: Annotated[Name, Field(description="填写技能或属性规范名称，优先用材料中的可用名称，首包未列的已有技能可按规范名提交。普通对话不强制检定。程序唯一解析后读取人物实际值；未知、歧义或缺值不掷骰、不消耗行动，不换技能代算。")]
    difficulty: Literal["regular", "hard", "extreme"]
    reason: Annotated[Text, Field(description="确认卡上显示的检定目的，只写玩家当前已知的信息。")]
    uses_action: bool
    success_description: Annotated[Text, Field(description="内部结算用。成功时落实的行动效果，调查发现以已有事实为限。")]
    failure_description: Annotated[Text, Field(description="内部结算用。失败时落实的行动效果，未能查明时保留未知。")]
    modifiers: Annotated[list[CheckModifier], Field(max_length=6)] = []

class MeleeDeclaration(Strict):
    actor_ref: Ref
    target_ref: Ref
    weapon_name: Annotated[Name, Field(description="填写行动者当前使用或另持有的武器名称，徒手填“徒手”。程序在该人物持有范围唯一解析并绑定技能/伤害；同名歧义按反馈区分，不填装备ID或数值。")]
    circumstances: Annotated[list[Circumstance], Field(max_length=6)] = []

class CombatResponse(Strict):
    model_config=ConfigDict(json_schema_extra=alternatives(
        ({"response":{"const":"fight_back"},"weapon_name":_STRING},["weapon_name"]),
        ({"response":{"const":"dodge"},"weapon_name":_NULL},[]),
        ({"response":{"const":"yield"},"weapon_name":_NULL,"circumstances":{"maxItems":0}},[])))
    response: Annotated[Literal["dodge", "fight_back", "yield"], Field(description="闪避 dodge，反击 fight_back，明确接受对方行动且不阻拦用 yield。玩家必须本人明确同意，沉默、犹豫或只说不反击都不能视为同意。")]
    weapon_name: Name | None = None
    circumstances: Annotated[list[Circumstance], Field(max_length=6)] = []

    @model_validator(mode="after")
    def response_weapon(self):
        if (self.response == "fight_back") != (self.weapon_name is not None):
            raise ValueError("反击须填写实际武器名称，闪避或让行时省略 weapon_name 或填 null。")
        if self.response=="yield" and self.circumstances:
            raise ValueError("让行不填检定修正。")
        return self

class ItemSelection(Strict):
    action_type: Literal["take_item", "drop_item"]
    actor_ref: Annotated[Ref, Field(description="take_item 填接收人，drop_item 填执行人。")]
    item_name: Annotated[Name, Field(description="已登记物品名称。同一人有多件同名物品时，照抄人物概况中的完整标签。")]
    from_holder: Annotated[Ref | None, Field(description="同名时可指定原持有人编号，原先无人持有填 null。名称唯一时省略。")] = None
    reason: Text

class WeaponSelection(Strict):
    action_type: Literal["equip_weapon"]
    actor_ref: Ref
    weapon_name: Name
    reason: Text

class NamedAcquisition(AcquireItem):
    weapon_type: Annotated[Name | None, Field(description="普通物件填null；作为武器时填写规范类型名称或登记别名，首包未列也可提交。类型目录不表示现场存在对应物品，程序绑定实际技能和伤害。")]

class EquipmentRequest(Strict):
    action: Annotated[Union[NamedAcquisition, ItemSelection, WeaponSelection], Field(discriminator="action_type")]

class AidRequest(Strict):
    actor_ref: Ref
    target_ref: Ref

class CompleteAction(Strict):
    actor_ref: Annotated[Ref, Field(description="本次花费主要行动的人物。交接时可以是递出者或接收者，须轮到此人行动。")]
    description: Annotated[Text | None, Field(description="简述已完成的主要行动。主动放弃行动时省略或填 null。")] = None

class ManeuverRequest(Strict):
    actor_ref: Ref
    target_ref: Ref
    goal: Annotated[Text, Field(description="本次战技实际试图完成的一项目的。")]
    circumstances: Annotated[list[Circumstance], Field(max_length=6)] = []
    on_success: Annotated[SuccessPlan, Field(description="胜出后由程序一次执行。首次取得未登记的场景物件用 acquire_item（name、actor_ref、reason）。夺取已登记的物品，在 consequences 中填 kind=take_item、item_name、from_holder 和接收人 actor_ref。缴械落地用 drop_weapon，参战变化用 participation。")]

class DamageRequest(Strict):
    target_ref: Ref
    source_actor_ref: Ref | None = None
    amount: DamageAmount
    reason: Annotated[Text, Field(description="已经发生的伤害来源与采用该伤害的裁定理由。")]

class ScheduleRequest(Strict):
    model_config=ConfigDict(json_schema_extra=alternatives(
        ({"operation":{"const":"add"},"definition":{"type":"object"},"schedule_ref":_NULL},["definition"]),
        ({"operation":{"const":"update"},"definition":{"type":"object"},"schedule_ref":_STRING},["schedule_ref","definition"]),
        ({"operation":{"const":"end"},"definition":_NULL,"schedule_ref":_STRING},["schedule_ref"])))
    operation: Literal["add", "update", "end"]
    schedule_ref: Annotated[Ref | None,Field(description="更新或结束已有事项时填其 id；新增时省略。")] = None
    definition: ScheduleDefinition | None = None
    reason: Text

    @model_validator(mode="after")
    def operation_fields(self):
        ScheduleAction.model_validate({"action_type":"combat_schedule",**self.model_dump()})
        return self

class ParticipationRequest(Strict):
    actor_ref: Ref
    can_participate: Annotated[bool, Field(description="true参与本场战斗，false暂停安排其行动与回应。")]
    reason: Annotated[Text, Field(description="本次参战状态判断的实际理由。")]

class Finish(Strict):
    model_config=ConfigDict(json_schema_extra=alternatives(
        ({"reply":{"pattern":r"\S"},"rule_refs":{"maxItems":0}},[]),
        ({"reply":{"pattern":r"^\s*$"},"rule_refs":{"minItems":1}},["rule_refs"])))
    end_combat: Annotated[bool, Field(description="冲突实际结束时填true；默认false。未完交锋、伤害或强制检定先按当前待办完成，再提交结束。提交结束正文前，确认正文中的物品取得、转交和放下均已通过工具落实。缺少变更时先用 manage_equipment 补齐。只读询问保持false。")] = False
    reply: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000),
        Field(description="面向玩家的完整Markdown正文。规则问题被rule_explanations主题覆盖时填写rule_refs且reply为空，由程序输出原文；目录外只依据本轮明确规则和公开事实，缺依据说明资料未覆盖，不凭记忆补规则。两种输出不能混填。")]
    rule_refs: Annotated[list[Literal["melee_dodge", "melee_fight_back", "melee_damage", "weapon_skills"]],
        Field(max_length=4, description="选择rule_explanations短主题目录的对应id，程序输出保存的原文。普通叙事留空。")] = []

    @model_validator(mode="after")
    def narration_or_rules(self):
        if bool(self.reply) == bool(self.rule_refs):
            raise ValueError("普通叙事填写reply且rule_refs留空；规则说明填写rule_refs且reply留空，二者必须选一。")
        return self

MODELS = {"request_combat_check": CheckRequest, "declare_melee_attack": MeleeDeclaration,
          "respond_to_attack": CombatResponse, "manage_equipment": EquipmentRequest,
          "first_aid": AidRequest, "complete_action": CompleteAction, "finish_combat_reply": Finish,
          "declare_combat_maneuver": ManeuverRequest, "apply_combat_damage": DamageRequest,
          "manage_combat_schedule": ScheduleRequest, "set_combat_participation": ParticipationRequest}

def schema_for(model):
    # The service supports ordinary native function calls. Local validation is
    # strict; no beta strict-mode or forced tool_choice is silently enabled.
    def normalize(value):
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if isinstance(value, dict):
            return {("anyOf" if k == "oneOf" else k): normalize(v)
                    for k, v in value.items() if k not in ("discriminator", "title")}
        return value
    return normalize(model.model_json_schema())

TOOLS = tuple({"type": "function", "function": {"name": name, "description": description,
    "parameters": schema_for(MODELS[name])}} for name, description in (
    ('request_combat_check', '发起一般技能或属性检定。首包未列也可提交规范名称。程序读取实际数值，生成确认卡；实掷后记录对应的成败描述。适用于普通检定，攻击、战技、伤害和医疗使用各自结算入口。'),
    ('declare_melee_attack', '声明当前角色的近战攻击。按人物实际持有的武器名称绑定技能与伤害，保存声明，普通交锋等待目标回应，未察觉的轮前行动只检定发起人。按玩家明确选择的武器与目标执行。'),
    ('respond_to_attack', '回应当前交锋。闪避、反击按对抗结算，反击胜出会结算伤害。明确让行用 yield，直接接受非伤害战技的既定后果。涉及直接攻击或伤害时仅发起方检定。'),
    ('manage_equipment', '仅更新物品状态。action 填对象。新物品用 acquire_item，已有物品用 take_item 直接交给接收人或用 drop_item 置为无人持有，换用已持有装备选 equip_weapon。若占用主要行动，操作成功后用 complete_action 结束实际行动者的机会。'),
    ('first_aid', '对指定人物实施急救。程序读取实际急救技能，准备确认并按既有伤势规则处理结果。'),
    ('complete_action', '结束当前人物的一次主要行动，用于主动放弃或无争议地完成行为，包括已登记且耗行动的取物。若 NPC 正要决定双方争执的结果，玩家有机会阻止且尚未表态，先用 declare_combat_maneuver 交给玩家回应。免费动作及已结算的行动无需调用。'),
    ('finish_combat_reply', '提交面向玩家的Markdown正文或引用规则主题。发布正文不会替玩家完成行动，轮号以程序为准。当前待办为resolution时，核对参战与后果后用本工具推进，返回continue时承接新待办继续主持。到玩家决策或确认处保存正文。冲突确已结束且强制后续处理完毕时提交end_combat=true。询问主持仅保存答复。'),
    ('declare_combat_maneuver', '声明当前角色的一次战技目标及成功后果计划。争夺物品必须在成功计划中指定取得方式。未登记用 acquire_item，已登记用 take_item（含已登记且落地的物件）。程序读取格斗与体格，在普通轮次组织回应和确认。未察觉的轮前行动只检定发起人，保留第一轮行动。'),
    ('apply_combat_damage', '为已经发生的环境或特殊原因建立单次伤害计划。程序按给定伤害公式或明确固定值确认/实掷，处理生命值、伤势及强制后续，并保存实际结果。'),
    ('manage_combat_schedule', '有明确时间约定时，在推进本次行动前登记。reminder 到期主动投递给导演，默认一次；ongoing_damage 由程序按期结算。add 新增，update 提交完整定义，end 提前取消。仅改描述保留计时。'),
    ('set_combat_participation', '同步人物的行动与回应资格。当前无法实质影响冲突且只能等待时设为 false，恢复时设为 true。仅敲门或抱怨可随正文描写。还可脱困、传递重要信息或协助他人时保留资格。')))

TOOL_SETS = {"action": TOOLS,
             "question": tuple(t for t in TOOLS if t["function"]["name"]=="finish_combat_reply")}

class Command(Strict):
    command_id: Ref
    expected_version: Annotated[int, Field(ge=0)]
    action: Literal["retry_opening", "message", "attack", "pass", "dodge", "fight_back", "confirm", "modify", "continue", "wait_round"]
    request_kind: Literal["action", "question"] = "action"
    message: Annotated[str, StringConstraints(max_length=2000)] = ""
    target_ref: Ref | None = None
    confirmation_ref: Ref | None = None
    work_ref: Ref | None = None

    @model_validator(mode="after")
    def bind(self):
        if self.request_kind=="question" and (self.action!="message" or self.target_ref or self.confirmation_ref or self.work_ref):
            raise ValueError("询问主持只接收文字问题，不能同时提交行动、确认或修改。")
        if self.action == "confirm" and not self.confirmation_ref:
            raise ValueError("确认必须引用程序给出的confirmation_ref")
        if self.action == "continue" and not self.work_ref:
            raise ValueError("继续必须引用原work_ref")
        if self.action == "message" and not self.message.strip():
            raise ValueError("行动描述不能为空")
        return self

class NewSession(Strict):
    mode: Literal["model", "rules"] = "model"
    opening: Literal["defend", "attack", "normal"] = "defend"
    scenario: Literal["duel", "team", "squad", "warehouse"] = "duel"
    loadout: Literal["club", "axe", "knife"] = "club"
