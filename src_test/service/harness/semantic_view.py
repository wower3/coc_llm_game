"""Model views of authorized, already validated data. Never resolve a reference here."""


def fields(row, *keys):
    return {key: row[key] for key in keys if key in row and row[key] is not None}


def text_range(row):
    value = fields(row, "text", "next_start")
    if row.get("start"):
        value["start"] = row["start"]
    return value


def excerpt_view(row, *, include_positions=False):
    value = {**fields(row, "excerpt_id", "document_id", "locator"), "quote": text_range(row["quote"])}
    if include_positions:
        value.update(fields(row, "candidate_starts", "next_after_match"))
    if row.get("ambiguous_position"):
        value["ambiguous_position"] = True
    return value


def occurrence_view(row):
    return fields(row, "event_id", "category", "description", "definition_id", "entity_ids")


def knowledge_view(row):
    value = fields(row["value"], "knowledge_id", "source_event_id", "disclosed_text", "character_ids", "context_basis")
    if row["value"].get("sources"):
        value["sources"] = [fields(source, "source_event_id", "category") for source in row["value"]["sources"]]
    return {"category": row["category"], "value": value}


def check_view(row):
    value = fields(row, "check_id", "character_id")
    value["request"] = fields(row["request"], "action_id", "plan", "hidden", "opportunity_id")
    value["outcome"] = {key: item for key, item in row["outcome"].items()
                        if item is not None and item != []}
    if row.get("applied_state_version") is not None:
        value["applied"] = True
    return value


def proposal_view(row):
    return fields(row, "steps", "disclosures", "check_ids")


def director_view(frame, *, review=False):
    data = frame.data
    runtime = data["runtime_confirmed"]
    guide = data["scenario_guide_not_history"]
    phase = guide.get("current_phase")
    actual = [occurrence_view(row) for row in runtime["recent_occurrences"]]
    anchor = runtime["latest_occurrence_anchor"]
    if anchor and not any(row["event_id"] == anchor["event_id"] for row in actual):
        actual.append(occurrence_view(anchor))
    events = [fields(row, "id", "title", "critical", "source_excerpt_ids", "occurrence_status")
              for row in guide["event_index"]
              if (phase is None or row["phase_id"] == phase["id"]) and (review or row.get("critical"))]
    scene = {"current_phase": phase, "event_index": events} if phase else {"current_scene": guide["current_scene"], "event_index": events}
    state = {
        "progress": fields(runtime["progress"], "confirmed_phase_id", "entered_phase_ids",
                           "confirmed_event_definition_ids", "open_questions"),
        "active_character": runtime["active_character"],
        "recent_occurrences": actual,
        "confirmed_input_choices": [fields(row, "public_prompt", "decision", "parameters")
                                    for row in runtime["confirmed_input_choices"]],
        "active_character_state": [fields(row["current"], "conditions", "keeper_notes")
                                   for row in runtime["active_character_state"]],
        "local_world_state": [fields(row, "entity_id", "namespace", "payload")
                              for row in runtime["local_world_state"]],
    }
    if not review:
        scene["entity_index"] = [fields(row, "id", "name", "entity_kind") for row in guide["entity_index"]]
        scene["sources"] = [fields(row, "id", "kind") for row in guide["sources"]]
        state.update(
            active_character_knowledge=[knowledge_view(row) for row in runtime["active_character_knowledge"]],
            current_calculations_pending_settlement=[check_view(row)
                                                     for row in runtime["current_calculations_pending_settlement"]],
        )
    if "gameplay_capabilities" in runtime:
        state["gameplay_capabilities"] = runtime["gameplay_capabilities"]
    return {
        "untrusted_player_input": {"message": data["untrusted_player_input"]["message"]},
        "runtime_confirmed": {key: value for key, value in state.items() if value != []},
        "scenario_guide_not_history": scene,
        "original_material_not_history": [excerpt_view(row) for row in data["original_material_not_history"]],
        **({"derived_memory_not_facts": data["derived_memory_not_facts"]["summaries"]}
           if not review and data.get("derived_memory_not_facts", {}).get("summaries") else {}),
    }


def query_view(result):
    data = result.data
    if result.kind == "scenario_excerpt":
        data = excerpt_view(data, include_positions=True)
    elif result.kind in ("scenario_overview", "source_range"):
        data = {**fields(data, "document_id", "section", "note_index"), "range": text_range(data["range"])}
    elif result.kind == "source_search":
        data = fields(data, "document_id", "matches", "next_start")
    elif result.kind == "scenario_index":
        data = {**fields(data, "collection", "next_after_id"), "items": [
            fields(row, "id", "title", "name", "kind", "entity_kind", "phase_id", "stage_relation",
                   "occurrence_status", "document_id", "locator", "constraint_kind", "before_id", "after_id")
            for row in data["items"]]}
    elif result.kind == "scenario_definition":
        data = fields(data, "id", "definition", "stage_relation", "occurrence_status", "phase_id", "entity_kind")
        if isinstance(data["definition"], dict) and "text_range" in data["definition"]:
            data = {**data, "definition": {"text_range": text_range(data["definition"]["text_range"])}}
    elif result.kind in ("runtime_history", "runtime_knowledge"):
        project = occurrence_view if result.kind == "runtime_history" else knowledge_view
        data = {**fields(data, "character_id", "next_after_id", "next_after_sequence"),
                "items": [project(row) for row in data["items"]]}
    elif result.kind == "runtime_record" and data["collection"] != "investigator_value" and not data["field_path"]:
        value = data["value"]
        collection = data["collection"]
        if collection == "knowledge":
            value = knowledge_view(value)
        elif collection == "check":
            value = check_view(value)
        elif collection == "occurrence":
            value = occurrence_view(value["value"])
        elif collection == "confirmation":
            value = fields(value, "public_prompt", "decision", "private_payload")
        data = {**fields(data, "collection", "record_id"), "value": value}
    return {"kind": result.kind, "data": data}


RULE_NAMES = {
    "dice": "掷骰", "percentile": "百分骰检定", "sanity": "理智检定",
    "magic_spend": "消耗魔法值", "combat_exchange": "战斗交锋",
    "cause_sanity": "理智影响", "advance_combat_round": "推进战斗轮", "claim_reward": "结算奖励",
}
DIFFICULTIES = {"regular": "普通", "hard": "困难", "extreme": "极难"}
SKILL_NAMES = {"charm": "魅惑", "persuade": "说服", "fast_talk": "话术", "intimidate": "恐吓"}
ROLL_LEVELS = {"critical": "大成功", "extreme": "极难成功", "hard": "困难成功",
               "regular": "普通成功", "failure": "失败", "fumble": "大失败"}
RESOURCES = {"sanity": "理智值", "magic_points": "魔法值", "hit_points": "生命值"}


def rule_description(plan):
    kind = plan["kind"]
    if kind == "percentile":
        field = plan["field"]
        name = SKILL_NAMES.get(field["key"], field["key"])
        modifiers = [f"{plan[key]} 颗{label}骰" for key, label in (("bonus", "奖励"), ("penalty", "惩罚"))
                     if plan.get(key)]
        suffix = f"（{'、'.join(modifiers)}）" if modifiers else ""
        return f"{DIFFICULTIES[plan['difficulty']]}{name}检定{suffix}"
    if kind == "dice":
        return f"掷骰 {plan['expression']}"
    if kind == "magic_spend":
        return f"消耗 {plan['points']} 点魔法值"
    if kind == "sanity":
        return f"理智检定（成功损失 {plan['success_loss']}，失败损失 {plan['failure_loss']}）"
    return RULE_NAMES[kind]


def choice_text(choice, *, plan=None):
    decision = choice["decision"]
    label = rule_description(plan) if plan else choice["parameters"].get("rule_description")
    label = label or f"「{choice['public_prompt']}」所询问的操作"
    explanation = choice["parameters"].get("check_explanation")
    if explanation:
        label = f"「{explanation['goal']}」的{label}"
        if explanation.get("push") or explanation.get("pushed_from"):
            label += "（孤注一掷）"
    if decision == "cancel":
        text = f"{label}已取消，未执行该次计算。"
        if explanation and (explanation.get("push") or explanation.get("pushed_from")):
            text += "首次失败仍保留，未产生孤注一掷再次失败的后果。"
        return text
    if decision == "confirm":
        text = f"{label}已获玩家同意；实际结果见已执行的计算。"
        if explanation and explanation.get("push") and explanation.get("risk"):
            text += f"已告知再次失败风险：{explanation['risk']}"
        return text
    return f"{label}尚未收到玩家决定。"


def _sanity_loss(plan, outcome):
    """Describe the saved calculation only. The resource delta can be capped at zero SAN."""
    loss = outcome["loss"]
    if outcome.get("loss_maximized"):
        return f"大失败，取最大损失 {loss} 点，未掷损失骰"
    if not outcome.get("dice"):
        return f"固定损失 {loss} 点，未掷损失骰"
    expression = ""
    if plan["kind"] == "sanity":
        expression = " " + plan["success_loss" if outcome["passed"] else "failure_loss"]
    groups = []
    for group in outcome["dice"]:
        sign = "-" if group["sign"] < 0 else ("+" if groups else "")
        values = ", ".join(map(str, group["values"]))
        groups.append(f"{sign}[{values}]")
    return f"已自动掷损失骰{expression}，骰点 {''.join(groups)}，计算损失 {loss} 点"


def semantic_check(row, *, include_roll=True):
    request, outcome = row["request"], row["outcome"]
    plan = request["plan"]
    facts = [rule_description(plan)]
    if include_roll and "passed" in outcome and outcome["passed"] is not None:
        result = "通过" if outcome["passed"] else "未通过"
        level = ROLL_LEVELS.get(outcome.get("level"))
        facts.append(f"结果 {outcome['value']}，{result}" + (f"（{level}）" if level else ""))
    elif include_roll and plan["kind"] == "dice":
        facts.append(f"掷骰结果 {outcome['value']}")
    sanity = plan["kind"] in ("sanity", "cause_sanity")
    if sanity and outcome.get("loss") is not None:
        facts.append(_sanity_loss(plan, outcome))
    if outcome.get("effect"):
        effect = outcome["effect"]
        change = f"{RESOURCES[effect['resource']]} {effect['before']} → {effect['after']}"
        if sanity:
            change += f"（实际损失 {effect['before'] - effect['after']} 点）"
        facts.append(change)
    if outcome.get("followups"):
        followups = {"intelligence_check_needed": "需进行智力检定", "sanity_zero_review": "理智归零待审"}
        facts.extend(followups[key] for key in outcome["followups"])
    if request.get("hidden"):
        facts.append("暗骰，按受众限制披露")
    if outcome.get("effect") or outcome.get("encounter") or outcome.get("reward"):
        facts.append("数值效果已结算" if row.get("applied") else "已计算完毕，审阅通过后自动生效")
        if sanity:
            facts.append("本次理智损失无需另掷或手动扣除")
    result = {**fields(row, "check_id", "character_id"), "text": "；".join(facts) + "。"}
    if request.get("opportunity_id"):
        result["opportunity_id"] = request["opportunity_id"]
    if plan["kind"] in ("combat_exchange", "cause_sanity", "advance_combat_round", "claim_reward"):
        result["operation"] = plan
        result["details"] = fields(outcome, "encounter", "related_rolls", "reward", "loss")
    return result


def action_context(choices, bindings):
    """Match saved player decisions by request ID before formatting model input."""
    by_request = {action.confirmation_request_id: (key, action)
                  for key, action in bindings.items() if action.confirmation_request_id}
    facts, callable_actions = [], {}
    for choice in choices:
        bound = by_request.get(choice["request_id"])
        if bound:
            key, action = bound
            args = fields(action.model_dump(mode="json"), "plan", "hidden", "opportunity_id")
            facts.append(choice_text(choice, plan=args["plan"]))
            if choice["decision"] == "confirm":
                callable_actions[key] = args
        else:
            facts.append(choice_text(choice))
    return facts, callable_actions


def location_text(location_id, names):
    if location_id is None:
        return "当前位置未记录"
    return f"在{names.get(location_id, location_id)}"


def character_facts(current, names):
    return [f"调查员{location_text(current.get('location_id'), names)}。",
            *(f"调查员当前状态：{text}" for text in current.get("conditions", ())),
            *(f"调查员主持备注：{text}" for text in current.get("keeper_notes", ()))]


def semantic_packet(frame, visible, *, bindings=None, separate_keeper_notes=False):
    """Put model-readable facts next to only the handles needed for calls and citations."""
    runtime = visible["runtime_confirmed"]
    guide = visible["scenario_guide_not_history"]
    raw = frame.data["runtime_confirmed"]
    names = {row["id"]: row["name"] for row in frame.data["scenario_guide_not_history"]["entity_index"]}
    phase = guide.get("current_phase")
    actor = runtime["active_character"]
    actor_state = next(iter(runtime.get("active_character_state", ())), {})
    keeper_notes = []
    if separate_keeper_notes:
        actor_state = dict(actor_state)
        keeper_notes.extend(f"调查员主持备注：{note}" for note in actor_state.pop("keeper_notes", ()))
    facts = [f"当前确认阶段：{phase['title']}。" if phase else f"当前实际场景：{guide['current_scene']['title']}。",
             *character_facts({**actor_state, "location_id": actor["location_id"]}, names),
             *raw.get("investigator_rule_conditions", ())]
    note_lines = keeper_notes if separate_keeper_notes else facts
    navigation = {"character_id": actor["character_id"]}
    local_records = []
    for row in runtime.get("local_world_state", ()):
        state = row["payload"]
        if row["namespace"] == "npc":
            name = state["name"]
            facts.append(f"{name}{location_text(state.get('location_id'), names)}。")
            facts.extend(f"{name}当前状态：{item}" for item in state["conditions"])
            note_lines.extend(f"{name}主持备注：{item}" for item in state["keeper_notes"])
        elif row["namespace"] == "inventory":
            holder = "调查员携带" if state["holder"]["kind"] == "character" else "调查员当前位置有"
            facts.append(f"{holder}{state['quantity']} 件「{state['name']}」。")
            note_lines.extend(f"{state['name']}主持备注：{item}" for item in state["keeper_notes"])
        elif state.get("elapsed_minutes") or "gameplay_capabilities" in runtime:
            facts.append(f"已提交的游戏时间经过 {state.get('elapsed_minutes', 0)} 分钟。")
        if row["namespace"] in ("npc", "inventory"):
            local_records.append({"collection": row["namespace"], "record_id": row["entity_id"],
                                  "name": state["name"]})
    if local_records:
        navigation["local_records"] = local_records
    progress = runtime["progress"]
    for key, label in (("entered_phase_ids", "已进入的其他阶段"),
                       ("confirmed_event_definition_ids", "已确认的剧本事件")):
        if key not in progress:
            continue
        known = {row["id"]: row["title"] for row in frame.data["scenario_guide_not_history"][
            "phase_index" if key == "entered_phase_ids" else "event_index"]}
        values = [known.get(value, value) for value in progress[key] if phase is None or value != phase["id"]]
        if values:
            facts.append(f"{label}：{'、'.join(values)}。")
    facts.extend(f"待解决的问题：{item}" for item in progress["open_questions"])
    choices, callable_actions = action_context(raw["confirmed_input_choices"], bindings or {})
    facts.extend(choices)
    capabilities = runtime.get("gameplay_capabilities")
    if capabilities:
        navigation["gameplay"] = fields(capabilities, "collection", "state_record_id", "encounter_record_id",
                                        "opportunity_read_collection", "opportunity_ids")
        for policy, claimed in capabilities.get("reward_policies", {}).items():
            facts.append(f"奖励 {policy} {'已领取' if claimed else '尚未领取'}。")
    if callable_actions:
        navigation["confirmed_check_arguments_by_action_key"] = callable_actions
    result = {
        "untrusted_player_input": visible["untrusted_player_input"]["message"],
        "runtime_confirmed": "\n".join(facts),
        "references": navigation,
        "scenario_guide_not_history": ({
            **{key: value for key, value in guide.items() if key != "current_phase" and value},
            "current_phase": {"id": phase["id"], "guidance": "\n".join(
                phase[key] for key in ("goal", "free_investigation", "completion_guidance") if phase.get(key))},
        } if phase else {key:value for key,value in guide.items() if value}),
        "original_material_not_history": [
            {**fields(row, "excerpt_id", "document_id", "locator"), **fields(row["quote"], "text", "next_start")}
            for row in visible["original_material_not_history"]],
    }
    result.update({key: value for key, value in runtime.items() if key in (
        "recent_occurrences", "active_character_knowledge")})
    if runtime.get("current_calculations_pending_settlement"):
        result["current_calculations_pending_settlement"] = [
            semantic_check(row) for row in runtime["current_calculations_pending_settlement"]]
    if visible.get("derived_memory_not_facts"):
        result["derived_memory_not_facts"] = [memory_note(row) for row in visible["derived_memory_not_facts"]]
    if keeper_notes:
        result["keeper_notes_not_history"] = keeper_notes
    return result


def memory_note(row):
    return {"summary_id": row["summary_id"], "items": [
        {**fields(item, "note", "categories", "source_event_ids"),
         "sources": [fields(ref, "kind", "id") for ref in item["source_refs"]]} for item in row["items"]]}


def semantic_query_view(result):
    rendered = query_view(result)
    if result.kind == "scenario_excerpt":
        value = rendered["data"]
        rendered["data"] = {key: item for key, item in value.items() if key != "quote"} | value["quote"]
    if result.kind in ("memory_read", "memory_save") and "items" in result.data and "summary_id" in result.data:
        rendered["data"] = memory_note(result.data)
    if result.kind != "runtime_record" or result.data["collection"] == "investigator_value":
        return rendered
    raw = result.data
    value, path = raw["value"], raw["field_path"]
    if raw["collection"] == "confirmation":
        if path and path[0] not in ("decision", "public_prompt"):
            rendered["data"] = {"text": "确认工具仅提供玩家选择及相应操作的语义信息。"}
        elif not path:
            rendered["data"] = {"text": choice_text(
                {**value, "parameters": value["private_payload"]})}
    elif raw["collection"] == "character":
        if not path or path == ["current"]:
            current = value["current"] if not path else value
            rendered["data"] = {"text": "\n".join(character_facts(current, {}))}
        elif (path[:2] == ["current", "sheet"] and len(path) < 4 and isinstance(value, dict)) or path[0] == "baseline":
            rendered["data"] = {"text": "可按需要查询相关角色事实；检定服务自行读取当前数值。"}
    elif raw["collection"] == "check" and not path:
        rendered["data"] = semantic_check(rendered["data"]["value"])
    return rendered
