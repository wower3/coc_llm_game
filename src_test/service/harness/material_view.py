"""Readable views of the current, already authorized material."""

import json

from .compact_input import CATEGORIES, compact_packet
from .semantic_view import check_view, fields, semantic_check, semantic_query_view


def facts(value):
    """Preserve meaningful authored values when displaying a record or operation."""
    return "；".join(f"{key} {json.dumps(item, ensure_ascii=False)}"
                     for key, item in value.items() if item is not None and item not in ([], {}))


def names_from(frame):
    names = {row["id"]: row["name"] for row in frame.data["scenario_guide_not_history"]["entity_index"]}
    names[frame.data["runtime_confirmed"]["active_character"]["character_id"]] = "当前调查员"
    return names


def scene_transition(moves, names):
    if moves:
        return "场景转换：" + "；".join(f"{names.get(origin, origin or '待确认位置')} → {names.get(target, target)}"
                                     for origin, target in moves)
    return ""


def brief_turn_history(frame, packet, *, inline_references=False):
    names = names_from(frame)
    lines = []
    for index, row in enumerate(frame.data["runtime_confirmed"].get("approved_turns", ()), 1):
        facts = row["facts"] or "已完成本轮行动。"
        index = row.get("number",index)
        if row.get("battle"):
            facts += "\n" + row["battle"]
        if row.get("aftermath"):
            facts += "\n战后续接｜" + row["aftermath"]
        movement = scene_transition(row["moves"], names)
        label = f" [{'、'.join(row['refs'])}]" if inline_references and row["refs"] else ""
        lines.append(f"回合 {index}{label}｜{facts}" + (f"\n{movement}" if movement else ""))
        if row["refs"] and not inline_references:
            directory = packet.setdefault("references", {}).setdefault("directory", [])
            directory.append(f"以上第 {index} 条回合记录 · 可查发生记录 {'、'.join(row['refs'])}")
    return lines


def occurrence_line(row):
    description = row["description"]
    text = description["text"] if isinstance(description, dict) else description
    if isinstance(description, dict) and description.get("next_start") is not None:
        text += "〔节选，可按记录引用读全文〕"
    return f"[{row['event_id']}] {CATEGORIES[row['category']]}｜{text}"


def knowledge_line(row):
    value = row["value"]
    sources = dict.fromkeys(CATEGORIES[source["category"]] for source in value.get("sources", ()))
    basis = "本轮语境回复" if value.get("context_basis") == "current_turn" else CATEGORIES[row["category"]]
    if sources and list(sources) != [basis]:
        basis += f"（来源：{'、'.join(sources)}）"
    return f"[{value['knowledge_id']}] {basis}｜{value['disclosed_text']}"


def material_packet(frame, visible, *, bindings=None, separate_keeper_notes=False):
    packet = compact_packet(frame, visible, bindings=bindings, separate_keeper_notes=separate_keeper_notes)
    refs = packet["references"]
    runtime = visible["runtime_confirmed"]
    entity_refs = refs.pop("entities", {})
    # The first line already names the current phase. An ID is available through the phase directory.
    refs.pop("confirmed_phase_id", None)
    refs.pop("character_id")
    records = refs.pop("local_records", ())
    directory = {key: f"{name} · 实体引用 {key}" for key, name in entity_refs.items()}
    for record in records:
        state = next(row["payload"] for row in runtime["local_world_state"]
                     if row["namespace"] == record["collection"] and row["entity_id"] == record["record_id"])
        key = state.get("definition_id")
        ref = f"{record['collection']}/{record['record_id']}"
        if key in directory:
            directory[key] += f" · 状态查询 {ref}"
        else:
            directory[ref] = f"{record['name']} · 状态查询 {ref}"
    for ref, description in refs.pop("events", {}).items():
        directory[ref] = f"{description} · 剧本事件引用 {ref}"
    if directory:
        refs["directory"] = list(directory.values())
    checks = refs.pop("confirmed_check_arguments_by_action_key", {})
    if checks:
        refs["confirmed_checks"] = list(checks)
    if not refs:
        packet.pop("references")
    if not packet["original_material_not_history"]:
        packet.pop("original_material_not_history")
    else:
        packet["original_material_not_history"] = [
            f"可引用摘录 [{row['excerpt_id']}]\n{row['text']}" + (
                "\n〔此处为节选，可用摘录引用续读〕" if "next_start" in row else "")
            for row in packet["original_material_not_history"]]
    if "recent_occurrences" in packet:
        packet["recent_occurrences"] = [occurrence_line(row) for row in runtime["recent_occurrences"]]
    if "active_character_knowledge" in packet:
        packet["active_character_knowledge"] = [knowledge_line(row) for row in runtime["active_character_knowledge"]]
    if "current_calculations_pending_settlement" in packet:
        packet["current_calculations_pending_settlement"] = [calculation_result(row)
                                                            for row in runtime["current_calculations_pending_settlement"]]
    if "derived_memory_not_facts" in packet:
        packet["derived_memory_not_facts"] = [memory_summary(row) for row in visible["derived_memory_not_facts"]]
    return packet


def calculation_result(check):
    outcome = check["outcome"]
    kind = check["request"]["plan"]["kind"]
    simple = kind in ("percentile", "dice", "sanity")
    view = semantic_check(check, include_roll=not simple)
    result = {"check_id": view["check_id"], "text": view["text"]}
    if simple:
        result["roll"] = outcome["value"]
        result.update(fields(outcome, "passed", "level"))
    if view.get("opportunity_id"):
        result["opportunity_id"] = view["opportunity_id"]
    if kind in ("combat_exchange", "cause_sanity", "advance_combat_round", "claim_reward"):
        result.update(fields(view, "operation", "details"))
    return result


def memory_summary(data):
    return {"ref": data["summary_id"], "notes": [
        f"{item['note']}〔{'、'.join(CATEGORIES[category] for category in item['categories'])}，"
        f"可查原记录 {'、'.join(ref['id'] for ref in item['source_refs'])}〕" for item in data["items"]]}


def _record_line(collection, state, names):
    name = state["name"]
    if collection == "npc":
        location = state.get("location_id")
        text = f"{name}位于{name_for(location, names)}。" if location else f"{name}的位置尚未记录。"
        text += "".join(f"当前状态：{item}。" for item in state["conditions"])
        if state["variables"]:
            text += "已记录状态：" + facts(state["variables"]) + "。"
    else:
        holder = state["holder"]
        kind = {"character": "调查员", "npc": "人物", "location": "地点"}[holder["kind"]]
        text = f"{name}共 {state['quantity']} 件，由{kind} {name_for(holder['id'], names)} 持有或存放。"
    return text + "".join(f"主持备注：{item}。" for item in state["keeper_notes"])


def name_for(ref, names):
    return names.get(ref, ref)


def _directory_item(row, data):
    relation = {"current": "当前阶段", "visited": "已到访阶段", "unentered": "未进入阶段"}
    status = {"recorded": "已有发生记录", "not_recorded": "尚无发生记录"}
    labels = [row.get("title") or row.get("name") or row.get("locator") or row.get("kind"),
              relation.get(row.get("stage_relation")), status.get(row.get("occurrence_status"))]
    if data["collection"] == "constraints":
        labels.append(f"{row['before_id']} 先于 {row['after_id']}（{row['constraint_kind']}）")
    return {"read_ref": row["id"], "text": " · ".join(filter(None, labels)) or row["id"]}


def read_material(result, *, frame, routing_hints=False):
    data, kind = result.data, result.kind
    if kind == "source_range":
        view = {"text": data["range"]["text"]}
        if "read_excerpt_ids" in data:
            view["evidence"] = data["read_excerpt_ids"]
            if not view["evidence"]:
                view["note"] = "这一段没有可直接引用的完整摘录。"
        else:
            view["note"] = "这段原文可供理解。需要引用时请读取对应摘录。"
        return {**view, **fields(data["range"], "next_start")}
    if kind == "scenario_excerpt":
        quote = data["quote"]
        view = {**fields(quote, "text", "next_start"), "evidence": [data["excerpt_id"]] if quote["text"] else []}
        if data["ambiguous_position"]:
            view.update(fields(data, "document_id", "candidate_starts", "next_after_match"))
            view["note"] = "这段原文在同一文档中重复。结合候选位置的上下文判断适用情境。"
        return view
    if kind == "source_search":
        return {"note": "正文搜索结果只供定位。用同一文档和 start 读原文。",
                "matches": [{"start": match["start"], "text": match["preview"]} for match in data["matches"]],
                **fields(data, "next_start")}
    if kind == "scenario_index":
        note = "目录引用可用来查资料。摘录读到正文后才可作证。"
        if not data["items"]:
            if data.get("room_directory"):
                return {"note": "当前可读目录没有匹配项。可直接使用首包已给的摘录。", "items": []}
            sources = list(dict.fromkeys(row["document_id"] for row in frame.data["original_material_not_history"]))
            if sources:
                return {"note": "目录没有匹配条目。可在本轮相关原文中按字面搜索，传 document 和 text。",
                        "items": [], "documents_to_search": sources[:4]}
            note = "目录没有匹配条目。先列出来源目录，再指定文档和搜索词查正文。"
        return {"note": note, "items": [{**_directory_item(row, data), **({"read_with": "read_scenario"} if routing_hints else {})}
                                       for row in data["items"]],
                **fields(data, "next_after_id")}
    if kind == "scenario_overview":
        return {"note": "剧本指引。", **fields(data["range"], "text", "next_start")}
    if kind == "scenario_definition":
        definition = data["definition"]
        if not isinstance(definition, dict):
            return {"value": definition}
        if "text_range" in definition:
            return fields(definition["text_range"], "text", "next_start")
        if data.get("field_path"):
            return {"value": definition}
        lines = [f"剧本定义 [{data['id']}]｜{definition.get('title') or definition.get('name') or ''}"]
        for key, label in (("goal", "目标"), ("free_investigation", "自由调查"),
                           ("completion_guidance", "完成依据"), ("description", "说明"), ("rationale", "依据")):
            if key in definition:
                lines.append(f"{label}｜{definition[key]}")
        if "before_id" in definition:
            lines.append(f"已确认的{ {'phase': '阶段', 'event': '事件'}[definition['kind']] }先后｜"
                         f"{definition['before_id']} 先于 {definition['after_id']}")
        if "phase_id" in definition:
            occurrence = "可重复" if definition["occurrence"] == "repeatable" else "一次性"
            critical = "关键事件" if definition["critical"] else "普通事件"
            recorded = "已记录发生" if data["occurrence_status"] == "recorded" else "尚无发生记录"
            lines.append(f"{critical}，{occurrence}，{recorded}｜所属阶段 {definition['phase_id']}")
        if definition.get("entity_ids"):
            lines.append(f"涉及实体｜{'、'.join(definition['entity_ids'])}")
        if (access := data.get("room_material_access")) is not None:
            if access["provided"]:
                lines.append(f"首包已给，可直接引用｜{'、'.join(access['provided'])}")
            if access["readable"]:
                lines.append(f"当前可用 read_scenario 查阅｜{'、'.join(access['readable'])}")
        else:
            lines.append(f"原文摘录可查｜{'、'.join(definition['source_refs'])}")
        return {"text": "\n".join(lines)}
    if kind == "runtime_history":
        return {"items": [occurrence_line(row) for row in data["items"]], **fields(data, "next_after_sequence")}
    if kind == "runtime_knowledge":
        return {"items": [knowledge_line(row) for row in data["items"]], **fields(data, "next_after_id")}
    if kind in ("memory_read", "memory_save") and "summary_id" in data:
        return memory_summary(data)
    if kind == "runtime_record" and data["collection"] != "investigator_value" and not data["field_path"]:
        collection, value = data["collection"], data["value"]
        if collection in ("npc", "inventory"):
            return {"text": _record_line(collection, value, names_from(frame))}
        if collection == "occurrence":
            return {"text": occurrence_line(value["value"])}
        if collection == "knowledge":
            return {"text": knowledge_line(value)}
        if collection == "check":
            return calculation_result(check_view(value))
    return semantic_query_view(result)["data"]
