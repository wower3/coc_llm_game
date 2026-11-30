"""Shorten the model-facing scene without changing the room snapshot."""

from .semantic_view import fields, semantic_packet


CATEGORIES = {
    "observation": "观察", "npc_statement": "人物说法", "player_hypothesis": "玩家猜测",
    "rule_result": "规则结果", "world_change": "世界变化", "mixed": "多种来源", "context_reply": "语境回复",
}


def compact_view(visible, *, review_events=(), review_sources=None):
    runtime = visible["runtime_confirmed"]
    guide = visible["scenario_guide_not_history"]
    local_entities = {runtime["active_character"]["location_id"]}
    local_entities.update(row["payload"].get("definition_id") for row in runtime.get("local_world_state", ()))
    local_entities.update(entity for row in runtime.get("recent_occurrences", ())
                          for entity in row.get("entity_ids", ()))
    entities = [row for row in guide.get("entity_index", ()) if row["id"] in local_entities]
    events = guide.get("event_index", ())
    if review_sources is not None:
        sources = set(review_sources)
        events = [row for row in events if row["id"] in review_events or row.get("critical")
                  or sources.intersection(row.get("source_excerpt_ids", ()))]
    compact_guide = {("current_phase" if "current_phase" in guide else "current_scene"):
                     guide.get("current_phase", guide.get("current_scene")), "event_index": events, "entity_index": entities}
    return {**visible, "scenario_guide_not_history": compact_guide}


def _occurrence(row):
    description = row["description"]
    text = description["text"] if isinstance(description, dict) else description
    if isinstance(description, dict) and description.get("next_start") is not None:
        text += "〔此处为摘录，可按记录引用读全文〕"
    return {**fields(row, "event_id", "definition_id", "entity_ids"),
            "text": f"{CATEGORIES[row['category']]}｜{text}"}


def _known(row):
    value = row["value"]
    return {**fields(value, "knowledge_id", "source_event_id", "sources", "context_basis"),
            "text": f"{CATEGORIES[row['category']]}｜{value['disclosed_text']}"}


def _event_description(row):
    text = ("关键事件：" if row.get("critical") else "") + row["title"]
    status = row.get("occurrence_status")
    if status and status != "not_applicable":
        text += "（已有发生记录）" if status == "recorded" else "（当前无发生记录）"
    if row.get("source_excerpt_ids"):
        text += f"。可查原文 {'、'.join(row['source_excerpt_ids'])}"
    return text


def compact_packet(frame, visible, *, bindings=None, separate_keeper_notes=False):
    packet = semantic_packet(frame, visible, bindings=bindings, separate_keeper_notes=separate_keeper_notes)
    guide = packet["scenario_guide_not_history"]
    references = packet["references"]
    phase = guide.get("current_phase")
    packet["scenario_guide_not_history"] = phase["guidance"] if phase else "当前实际场景：" + guide["current_scene"]["title"]
    if phase:
        references["confirmed_phase_id"] = phase["id"]
    if guide.get("entity_index"):
        references["entities"] = {row["id"]: row["name"] for row in guide["entity_index"]}
    if guide.get("event_index"):
        references["events"] = {row["id"]: _event_description(row) for row in guide["event_index"]}
    for excerpt in packet["original_material_not_history"]:
        excerpt.pop("locator", None)
    if "recent_occurrences" in packet:
        packet["recent_occurrences"] = [_occurrence(row) for row in packet["recent_occurrences"]]
    if "active_character_knowledge" in packet:
        packet["active_character_knowledge"] = [_known(row) for row in packet["active_character_knowledge"]]
    return packet
