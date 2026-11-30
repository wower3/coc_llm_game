"""Model access to a single investigator value and committed rule conditions."""

from pydantic import TypeAdapter

from src_test.domain.game.context import (
    ContextError, ContextRecordUnavailable, InvestigatorValueQuery, ModelRuntimeRecordQuery,
)
from src_test.domain.game.encounter_rules import EncounterState


MODEL_RECORD = TypeAdapter(ModelRuntimeRecordQuery | InvestigatorValueQuery)
RECORD_DESCRIPTION = (
    "查已提供引用对应的房间记录。调查员状态见当前情境。"
    "仅在需要回答单项数值问题或核对明确门槛时用 investigator_value。普通检定由规则程序自行取值。"
)


class InvestigatorReadRejected(ContextError):
    def __init__(self, code, instruction):
        self.code = code
        self.instruction = instruction
        super().__init__(code)


def scoped_record_tools(tools):
    parameters = {"type": "object", **MODEL_RECORD.json_schema()}
    return tuple({**tool, "description": RECORD_DESCRIPTION, "parameters": parameters}
                 if tool["name"] == "runtime_record" else tool for tool in tools)


def invoke_model_read(contexts, claim, binding, name, arguments, *, scoped, protect):
    if name != "runtime_record" or not protect:
        return contexts.invoke(claim, binding, name, arguments)
    collection = arguments.get("collection")
    if collection == "character":
        hint = "需要单项读数时使用 investigator_value。" if scoped else ""
        raise InvestigatorReadRejected("investigator_sheet_not_available",
            f"角色状态已在当前情境。普通检定由规则程序自行读取数值。{hint}")
    if scoped and collection == "investigator_value":
        request = InvestigatorValueQuery.model_validate(arguments)
        try:
            return contexts.investigator_value(claim, binding, request)
        except ContextRecordUnavailable:
            raise InvestigatorReadRejected("investigator_value_not_available",
                "当前调查员没有这项可读取的数值；无需改用角色卡路径。") from None
    if scoped:
        ModelRuntimeRecordQuery.model_validate(arguments)
    try:
        return contexts.invoke(claim, binding, name, arguments)
    except ContextRecordUnavailable:
        if collection == "gameplay" and arguments.get("record_id") == "current":
            raise InvestigatorReadRejected("room_gameplay_not_enabled",
                "本房间未启用额外玩法。普通检定可以直接交给规则工具。") from None
        raise


def without_investigator_sheet(data):
    runtime = data["runtime_confirmed"]
    states = [{**row, "current": {key: value for key, value in row["current"].items() if key != "sheet"}}
              for row in runtime["active_character_state"]]
    return {**data, "runtime_confirmed": {**runtime, "active_character_state": states}}


def encounter_conditions(payload, elapsed, character_id):
    actor = EncounterState.model_validate(payload).investigators.get(character_id)
    if actor is None:
        return []
    facts = []
    if actor.major_wound:
        facts.append("调查员处于重伤状态。")
    injury = {"unconscious": "调查员已昏迷。", "dying": "调查员处于濒死状态。", "dead": "调查员已死亡。"}
    if actor.injury in injury:
        facts.append(injury[actor.injury])
    episode = actor.insanity
    if episode and elapsed < episode.until_elapsed:
        facts.append(f"调查员仍处于暂时性疯狂，距离该状态结束还有 {episode.until_elapsed - elapsed} 个游戏分钟。")
        rounds = episode.bout_until_round - actor.round
        if rounds <= 0:
            facts.append("本次短时发作已经结束。")
        elif episode.bout == "scream":
            facts.append(f"本次发作表现为尖叫，剩余 {rounds} 轮。")
        else:
            facts.append(f"本次发作尚在持续，剩余 {rounds} 轮；具体表现依据已确认记录裁定。")
    return facts
