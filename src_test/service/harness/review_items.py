"""Map model-visible review item labels back to the exact pending proposal."""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from src_test.domain.game.contracts import Contract, RecordID, Text
from src_test.domain.game.review import ReviewNote, SemanticReviewResult

from .material_view import CATEGORIES, facts, name_for, scene_transition


OPERATIONS = {
    "move_character": "移动调查员", "transfer_item": "转交物品", "update_world": "更新世界状态",
    "modify_value": "修改数值", "update_npc": "更新人物状态", "advance_time": "推进时间", "transfer_cash": "转移钱款",
    "transfer_quantity": "转移物品数量", "set_condition": "调整状态",
}
DETAILS = {
    "character_id": "调查员", "npc_id": "人物", "item_id": "物品", "location_id": "位置",
    "from_location_id": "起点", "to_location_id": "终点", "add_location_ids": "增加地点",
    "elapsed_minutes": "经过分钟", "minutes": "分钟", "conditions": "状态", "variables": "其他变化",
    "condition": "状态", "present": "是否附加", "until_elapsed": "到期分钟", "subject": "对象",
    "expected_holder": "原持有者", "destination": "接收者", "quantity": "数量",
    "cents": "金额（分）", "from_account": "转出账户", "to_account": "接收账户",
}
EVIDENCE_KINDS = {"source_excerpt_ids": "source_excerpt", "event_ids": "game_event", "check_ids": "check_result"}


class ReviewItemsError(ValueError):
    pass


class ReviewApprovalSummary(Contract):
    verdict: Literal["approve"]
    summary: Annotated[Text, Field(max_length=2000)]


class ReviewApproval(ReviewApprovalSummary):
    evidence: Annotated[tuple[RecordID, ...], Field(max_length=24,
        description="只填实际提供的原文、历史或检定编号。")] = ()


SINGLE_FEEDBACK_REPLY = TypeAdapter(ReviewNote | ReviewApproval)
REVIEW_DECISION_REPLY = TypeAdapter(ReviewNote | ReviewApprovalSummary)


def decode_review_note(value, proposal, exposure, aliases, *, approval_summary_only=False):
    if isinstance(value, dict) and value.get("verdict") in ("revise", "reject", "uncertain"):
        # Preserve an actionable non-approval even if the model echoes extra metadata.
        return ReviewNote.model_validate({"verdict": value["verdict"], "feedback": value.get("feedback")})
    if approval_summary_only:
        if isinstance(value, dict):
            value = {key: item for key, item in value.items() if key != "evidence"}
        approval = ReviewApprovalSummary.model_validate(value)
        return SemanticReviewResult(verdict=approval.verdict, summary=approval.summary)
    result = ReviewApproval.model_validate(value)
    return decode_review_items(result.model_dump(mode="json"), proposal, exposure, aliases, grouped=True, compact=True)


def _step_labels(proposal, *, grouped=False, compact=False):
    used = {}
    labels = []
    for index, step in enumerate(proposal.steps, 1):
        if not compact:
            labels.append((f"F1.{index}" if grouped else f"F{index}", ""))
            continue
        if step.kind == "record_occurrence":
            title = CATEGORIES[step.value.category]
        else:
            title = {"move_character": "位置变更", "revise_progress": "阶段变更",
                     "grant_knowledge": "授予知识"}.get(step.kind, OPERATIONS.get(step.kind, step.kind))
        used[title] = used.get(title, 0) + 1
        if used[title] > 1:
            title += str(used[title])
        labels.append((f"F1.{title}", title))
    return labels


def _path_labels(proposal, *, grouped=False, compact=False):
    paths = {"整体": ()}
    if grouped:
        paths["F1"] = ("steps",)
    for index, (step, (ref, _)) in enumerate(zip(proposal.steps, _step_labels(proposal, grouped=grouped, compact=compact))):
        root = ("steps", str(index))
        paths[ref] = root
        if step.kind == "record_occurrence":
            paths[f"{ref}.正文"] = (*root, "value", "description")
            paths[f"{ref}.类别"] = (*root, "value", "category")
            paths[f"{ref}.依据"] = (*root, "value", "evidence")
        elif step.kind == "grant_knowledge":
            paths[f"{ref}.正文"] = (*root, "value", "disclosed_text")
            paths[f"{ref}.受众"] = (*root, "value", "character_ids")
            paths[f"{ref}.依据"] = (*root, "value", "source_event_id")
        elif step.kind == "revise_progress":
            paths[f"{ref}.依据"] = (*root, "value", "evidence")
        else:
            paths[f"{ref}.依据"] = (*root, "evidence")
        if compact:
            number = f"F1.{index + 1}"
            for label, path in tuple(paths.items()):
                if label == ref or label.startswith(ref + "."):
                    paths[number + label[len(ref):]] = path
    for index, disclosure in enumerate(proposal.disclosures):
        ref = f"P{index + 1}"
        root = ("disclosures", str(index))
        paths[ref] = root
        paths[f"{ref}.正文"] = (*root, "text")
        paths[f"{ref}.受众"] = (*root, "character_ids")
        paths[f"{ref}.依据"] = (*root, "context_basis" if disclosure.context_basis else "source_event_ids")
    return paths


def review_item_schema(*, grouped=False, compact=False):
    schema = SemanticReviewResult.model_json_schema()
    issue = schema["$defs"]["ReviewIssue"]["properties"]
    del issue["target_path"]
    targets = "F1、F1.1.依据、P1.受众或 P1.依据" if grouped else "F1、F1.类别、P1.受众或 P1.依据"
    if compact:
        targets = "F1、F1.观察、F1.位置变更、P1.受众或 P1.依据"
    issue["target"] = {"type": "string", "default": "整体",
                       "description": f"如 {targets}。全局问题用 整体。"}
    guidance = ("填写本版提供的原文、历史或检定编号。F1、F1.1、P1 等候选编号用于 target。"
                if grouped else "填写一个实际已读的依据 ID。")
    for fields in (schema["properties"], issue):
        fields["evidence"]["items"] = {"type": "string", "description": guidance}
    issue["revision_hint"]["description"] = "verdict 为 revise 时必填，说明可执行的修订方向。"
    schema["allOf"] = [{
        "if": {"properties": {"verdict": {"const": "revise"}}},
        "then": {"properties": {"issues": {"items": {
            "required": ["revision_hint"], "properties": {"revision_hint": {"minLength": 1}}
        }}}},
    }]
    del schema["$defs"]["EvidenceReference"]
    return schema


def decode_review_items(value, proposal, exposure, aliases=None, *, grouped=False, compact=False):
    paths = _path_labels(proposal, grouped=grouped, compact=compact)
    if not isinstance(value, dict):
        return SemanticReviewResult.model_validate(value)
    issues = value.get("issues", [])
    if not isinstance(issues, list):
        return SemanticReviewResult.model_validate(value)
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        target = issue.pop("target", "整体")
        if "target_path" in issue or not isinstance(target, str) or target not in paths:
            raise ReviewItemsError("review.issue.unknown_target")
        issue["target_path"] = paths[target]
        hint = issue.get("revision_hint")
        if value.get("verdict") == "revise" and (not isinstance(hint, str) or not hint.strip()):
            raise ReviewItemsError("review.issue.missing_revision_hint")
    for entry in (value, *issues):
        if not isinstance(entry, dict) or "evidence" not in entry or not isinstance(entry["evidence"], list):
            continue
        evidence = []
        for ref in entry["evidence"]:
            if grouped and isinstance(ref, str) and ref in paths:
                # A candidate location carries no authority as evidence.
                continue
            if aliases and isinstance(ref, str):
                ref = aliases.get(ref, ref)
            kinds = [kind for key, kind in EVIDENCE_KINDS.items()
                     if isinstance(ref, str) and ref in exposure.values[key]]
            if len(kinds) != 1:
                if grouped and value.get("verdict") == "revise":
                    # A request to supply evidence may arrive with prose where an ID
                    # was expected. Do not turn that prose into a usable reference.
                    continue
                raise ReviewItemsError("review.evidence.not_provided_or_ambiguous")
            evidence.append({"kind": kinds[0], "id": ref})
        entry["evidence"] = evidence
    return SemanticReviewResult.model_validate(value)


def render_candidate(proposal, names, aliases=None, *, grouped=False, compact=False, shared=False, plain_labels=False,
                     candidate_version=None):
    labels = _step_labels(proposal, grouped=grouped, compact=compact)
    local = {step.value.event_id: label for step, (label, _) in zip(proposal.steps, labels)
             if step.kind == "record_occurrence"}

    def refs(ids):
        return "、".join(local.get(ref, (aliases or {}).get(ref, ref)) for ref in ids)

    def audience(ids):
        return "、".join(name_for(ref, names) for ref in ids)

    operations = []
    first = next(iter(proposal.steps), None)
    shared_heading = (compact and first is not None and first.kind == "record_occurrence"
              and first.value.category == "observation"
              and all(step.kind == "move_character" and len(step.evidence) == 1
                      and step.evidence[0].kind == "game_event" and step.evidence[0].id == first.value.event_id
                      for step in proposal.steps[1:]))
    displayed_locations = {step.to_location_id for step in proposal.steps[1:]} if shared_heading else set()
    for step, (label, title) in zip(proposal.steps, labels):
        if proposal.fact_summary is not None:
            if step.kind == "move_character":
                continue
            if step.kind == "record_occurrence":
                if step.value.definition_id:
                    operations.append(f"拟确认剧本事件：{step.value.definition_id}")
                continue
        if step.kind == "record_occurrence":
            value = step.value
            text = value.description if compact else f"{CATEGORIES[value.category]}｜{value.description}"
            if value.definition_id:
                text += f"\n拟确认剧本事件：{value.definition_id}"
            entities = [ref for ref in value.entity_ids if ref not in displayed_locations]
            if entities:
                text += f"\n涉及：{'、'.join(name_for(ref, names) for ref in entities)}"
            evidence = value.evidence
        elif step.kind == "revise_progress":
            value = step.value
            text = f"拟调整至阶段 {value.phase_id}。理由：{value.rationale}"
            if value.open_questions:
                text += f"\n待解决：{'、'.join(value.open_questions)}"
            evidence = value.evidence
        elif step.kind == "grant_knowledge":
            value = step.value
            prefix = "" if compact else "拟授予知识｜"
            source = "" if shared else f"｜依据 {refs([value.source_event_id])}"
            text = f"{prefix}受众 {audience(value.character_ids)}{source}\n{value.disclosed_text}"
            evidence = ()
        elif step.kind == "modify_value":
            subject = "世界" if step.target_kind == "world" else name_for(step.target_id, names)
            action = "增减" if step.operation == "add" else "设为"
            text = f"{subject} · {step.field} {step.before} → {step.after}（{action} {step.amount}）。{step.reason}"
            evidence = step.evidence
        elif compact and step.kind == "move_character":
            origin = name_for(step.from_location_id, names) if step.from_location_id else "待确认位置"
            text = f"{origin} → {name_for(step.to_location_id, names)}"
            evidence = step.evidence
        else:
            data = step.model_dump(mode="json", exclude={
                "kind", "evidence", "expected_elapsed", "expected_from_cents", "expected_to_cents",
                "expected_quantity", "expected_present", "new_item_id",
            })
            if step.kind == "update_npc":
                data["location_id"] = data["location_id"] or "无记录位置"
                data["conditions"] = data["conditions"] or "无状态"
            details = {DETAILS.get(key, key): name_for(item, names) if isinstance(item, str) else item
                       for key, item in data.items()}
            text = facts(details) if compact else f"{OPERATIONS[step.kind]}｜{facts(details)}"
            evidence = step.evidence
        if evidence and not shared and not shared_heading:
            text += f"\n依据：{refs(ref.id for ref in evidence)}"
        operations.append(f"{title}：{text}" if compact else f"{label} {text}")

    program_operations = []
    if proposal.fact_summary is not None:
        program_operations = operations
        moves = [(step.from_location_id, step.to_location_id) for step in proposal.steps if step.kind == "move_character"]
        movement = scene_transition(moves, names)
        fact_label = f"F{candidate_version}" if candidate_version is not None else "F" if plain_labels else "F1"
        operations = [f"{fact_label}｜{proposal.fact_summary}" + (f"\n{movement}" if movement else "")]
    elif grouped:
        fact_label = f"F{candidate_version}" if candidate_version is not None else "F" if plain_labels else "F1"
        heading = f"{fact_label}｜{proposal.action_label or '本轮拟结算'}" if compact else f"{fact_label} 本轮拟结算"
        if shared_heading and not shared:
            heading += f"｜依据 {refs(ref.id for ref in first.value.evidence)}"
        operations = [heading + "\n" + (("\n" if compact else "\n\n").join(operations) or "本轮无拟结算操作。")]

    def player_label(index):
        if candidate_version is not None:
            return f"P{candidate_version}" + (f".{index}" if len(proposal.disclosures) > 1 else "")
        return "P" if plain_labels and len(proposal.disclosures) == 1 else f"P{index}"

    disclosures = [
        f"{player_label(index)} 受众 {audience(item.character_ids)}"
        f"{'' if shared else '｜依据 ' + (refs(item.source_event_ids) or '本轮语境回复')}\n{item.text}"
        for index, item in enumerate(proposal.disclosures, 1)
    ]
    return {"ordered_steps": operations, "player_text": disclosures,
            **({"program_operations": program_operations} if program_operations else {})}


def revision_issues(issues, candidate, aliases=None, *, grouped=False, compact=False):
    paths = _path_labels(candidate, grouped=grouped, compact=compact) if candidate is not None else {"整体": ()}
    labels = sorted(paths, key=lambda label: len(paths[label]), reverse=True)
    lines = []
    for issue in issues:
        label = next(label for label in labels if issue.target_path[:len(paths[label])] == paths[label])
        evidence = "、".join((aliases or {}).get(ref.id, ref.id) for ref in issue.evidence)
        lines.append(f"{label}｜{issue.explanation}" + (f"\n依据：{evidence}" if evidence else "")
                      + (f"\n修订方向：{issue.revision_hint}" if issue.revision_hint else ""))
    return lines


def render_revision(feedback, names, *, grouped=False, compact=False, shared=False, plain_labels=False,
                    candidate_version=None):
    candidate = feedback.proposal
    issues = revision_issues(feedback.issues, candidate, grouped=grouped, compact=compact)
    view = {"issues": issues or [feedback.summary],
            "instruction": ("根据已有依据修改事实和正文。审阅指出缺少会影响裁定的资料时再查询。"
                            "沿用本轮真实检定，用 propose_turn 重新提交完整候选。")}
    if candidate is not None:
        view["rejected_candidate"] = render_candidate(candidate, names, grouped=grouped, compact=compact, shared=shared,
                                                       plain_labels=plain_labels, candidate_version=candidate_version)
    return view
