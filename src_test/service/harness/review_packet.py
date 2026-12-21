"""The evidence actually delivered to a tool-free settlement reviewer."""

from src_test.domain.game.settlement import GrantKnowledge
from src_test.domain.scenario.releases import PDFRoomTrialBundle
from src_test.service.knowledge_projection import project_knowledge, public_information
from src_test.service.memory_service import occurrence_from_record

from .director_exposure import Exposure
from .input_sections import check_line
from .material_view import CATEGORIES, brief_turn_history, calculation_result, names_from
from .model_messages import encoded
from .review_items import render_candidate
from .semantic_view import check_view, semantic_packet


def proposal_evidence(proposal):
    step_evidence = (
        ref for step in proposal.steps for ref in getattr(getattr(step, "value", step), "evidence", ())
    )
    return tuple(dict.fromkeys((*proposal.shared_evidence, *step_evidence)))


def ending_material(scenario, key="ending"):
    """The complete text of one authored material, whichever bundle shape holds it.

    The Director reads materials through read_scenario; the reviewer never does. When
    the Director declares the case ended, the reviewer needs the same ending text to
    judge whether the closure actually holds.
    """
    definition = getattr(scenario, "definition", None)
    materials = getattr(scenario, "materials", None) or getattr(definition, "materials", None) or {}
    material = materials.get(key)
    if material is None:
        return None
    excerpts = {row.id: row.text for row in definition.excerpts}
    parts = [excerpts[ref] for ref in material.refs if excerpts.get(ref)]
    return "\n\n".join(parts) or None


def _history(context, proposal, evidence, *, include_latest=True):
    occurrences = {row.event_id: row for row in context.history if row.payload.get("record_type") == "occurrence"}
    selected = {ref.id for ref in evidence if ref.kind == "game_event"}
    selected.update(ref for disclosure in proposal.disclosures for ref in disclosure.source_event_ids)
    selected.update(step.value.source_event_id for step in proposal.steps if isinstance(step, GrantKnowledge))
    if occurrences and include_latest:
        selected.add(next(reversed(occurrences)))
    return [occurrence_from_record(row) for ref, row in occurrences.items() if ref in selected]


def _known(context, proposal, history, names):
    recipients = {c for disclosure in proposal.disclosures for c in disclosure.character_ids}
    recipients.update(c for step in proposal.steps if isinstance(step, GrantKnowledge) for c in step.value.character_ids)
    history_ids = {row.value.event_id for row in history}
    grants = project_knowledge(session_id=context.session_id, release_id=context.release_id,
        bundle_hash=context.bundle_hash, state_version=context.progress.state_version,
        history=context.history, states=context.states)
    lines = {}
    for grant in grants:
        audience = recipients.intersection(grant.value.character_ids)
        if not audience:
            continue
        info = public_information(grant).model_dump()
        refs = info.get("source_event_ids") or (info.get("source_event_id"),)
        if history_ids.intersection(refs):
            label = "、".join(names.get(ref, ref) for ref in sorted(audience))
            lines[grant.value.knowledge_id] = f"{label}｜{CATEGORIES[grant.category]}｜{info['text']}"
    return lines


def evidence_packet(frame, visible, context, proposal, cited_checks, prompt, schema, *,
                    grouped=False, compact=False, shared=False, prior=None, version=1, max_chars=None,
                    semantic_push=False, scene_consistency=False, plain_labels=False, fact_summary_prompt=None,
                    versioned_labels=False, branch=None):
    existing = semantic_packet(frame, visible, separate_keeper_notes=True)
    evidence = proposal_evidence(proposal)
    history = _history(context, proposal, evidence, include_latest=not semantic_push)
    checks = (*context.checks, *cited_checks)
    names = names_from(frame)
    labels = dict(prior.labels) if prior else {}
    for prefix, ids in (("H", (row.value.event_id for row in history)),
                        ("C", (row.check_id for row in checks)),
                        ("Q", (row.ref for row in proposal.investigator_value_evidence))):
        count = sum(label.startswith(prefix) for label in labels.values())
        for ref in ids:
            if ref not in labels:
                count += 1
                labels[ref] = f"{prefix}{count}"
    exposure = Exposure()
    observations = {}
    for row in history:
        value = row.value
        exposure.add("event_ids", value.event_id)
        observations[value.event_id] = f"[{labels[value.event_id]}] 已发生｜{CATEGORIES[value.category]}｜{value.description}"
    known = _known(context, proposal, history, names)
    state = [existing["runtime_confirmed"], *observations.values()]
    if semantic_push:
        facts = brief_turn_history(frame, {})
        if facts:
            state.extend(("已批准的历史回合 F", *facts))
        choices = frame.data["runtime_confirmed"]["confirmed_input_choices"]
        notices = [row["public_prompt"] + "\n玩家选择：" + ("同意掷骰" if row["decision"] == "confirm" else "取消，未执行")
                   for row in reversed(choices) if row["parameters"].get("check_explanation")]
        if notices:
            state.extend(("本轮检定申请与玩家决定", *notices))
    if known:
        state.extend(("受众已有获知记录", *known.values()))
    materials = {}
    excerpts = {row.id: row for row in context.scenario.definition.excerpts}
    map_texts = ({material.refs[0]: material.map_text for material in context.scenario.materials.values() if material.map_text}
                 if isinstance(context.scenario, PDFRoomTrialBundle) else {})
    for ref in evidence:
        if ref.kind == "source_excerpt":
            excerpt = excerpts[ref.id]
            exposure.add("source_excerpt_ids", ref.id)
            materials[ref.id] = f"[{ref.id}] 同版原文摘录\n{excerpt.text}"
            if ref.id in map_texts:
                materials[ref.id] += "\n\n同版地图文字说明（据原图整理）\n" + map_texts[ref.id]
    hidden = {rule.id: rule for rule in context.scenario.definition.hidden_checks}
    for check in checks:
        exposure.add("check_ids", check.check_id)
        details = calculation_result(check_view(check.model_dump(mode="json")))
        details["check_id"] = labels[check.check_id]
        applied = "已结算" if check.applied_state_version is not None else "已执行，后果待结算"
        materials[check.check_id] = f"{check_line(details)} {applied}。"
        rule = hidden.get(check.request.hidden_rule)
        if rule:
            materials[check.check_id] += f"\n\n[{labels[check.check_id]}] 暗骰触发：{rule.trigger}。玩家可知：{rule.player_view}"
    for row in proposal.investigator_value_evidence:
        materials[row.ref] = f"[{labels[row.ref]}] 程序读取的当前调查员角色卡单项结果｜{row.text}"
    candidate = render_candidate(proposal, names, labels, grouped=grouped, compact=compact, shared=shared,
                                 plain_labels=plain_labels, candidate_version=version if versioned_labels else None)
    proposed = [("导演拟结算步骤", "\n\n".join(candidate["ordered_steps"]) or "本轮没有拟结算步骤。")]
    if scene_consistency:
        from .scene_connections import scene_position_comparison
        proposed.insert(0, ("本轮位置核对", scene_position_comparison(context, proposal,
                                                                  frame.data.get("scene_connections"),
                                                                  plain_labels=plain_labels)[2]))
    if candidate.get("program_operations"):
        proposed.append(("拟执行的程序操作", "\n".join(candidate["program_operations"])))
    proposed.append(("导演拟发正文（全文）", "\n\n".join(candidate["player_text"]) or "本轮没有拟发正文。"))
    proposed.append(("本版申请战斗", "是" if proposal.combat else "否"))
    if proposal.ending_flag:
        ending = ending_material(context.scenario)
        if ending:
            proposed.append(("导演判定本轮收尾｜结局材料全文", ending))
    if context.scene_copy is not None:
        from .scene_condition_agent import movement
        origin, destination = movement(context, proposal)
        if proposal.scene_path and len(proposal.scene_path) > 1:
            from .scene_routes import route_packet
            from src_test.domain.game.scene_connections import SceneConnections
            topology = SceneConnections(bundle_hash=context.scene_copy.source_bundle_hash, connections=tuple({
                "origin": e.origin, "destination": e.destination, "condition": e.travel_requirement,
                "source_refs": e.source_refs} for e in context.scene_copy.decomposition.connections))
            route = route_packet(context.scene_copy, topology, proposal.scene_path)
            lines = ["本版实际采用路线：" + " → ".join(route["path"])]
            for index, segment in enumerate(route["segments"], 1):
                lines.append(f"第{index}段：{segment['from']} → {segment['to']}\n"
                    f"{segment['from']}的离开条件：{segment['exit_condition']}\n"
                    f"{segment['to']}的进入条件：{segment['entry_condition']}\n行程要求：{segment['travel_requirement']}")
            lines.append("以上为本局副本中更新前的条件；逐段核对行动、F、P和实际位置，查询不等于发生，未采用的后续路径不算抵达。")
            proposed.append(("本轮连续场景转换", "\n\n".join(lines)))
        elif origin != destination:
            scenes = context.scene_copy.decomposition.scenes
            proposed.append(("本轮场景转换", f"场景由“{scenes[origin].title}”转换为“{scenes[destination].title}”。\n"
                f"{scenes[origin].title}的离开条件：{scenes[origin].exit_condition}\n"
                f"{scenes[destination].title}的进入条件：{scenes[destination].entry_condition}"))
    sections = [
        ("已确认状态与受众已知", "\n\n".join(state)),
        ("玩家本轮原话", existing["untrusted_player_input"]),
        ("本轮可直接引用的材料", "\n\n".join(materials.values()) or "本轮未提交额外证据。"),
    ]
    records = {**observations, **known, **materials}
    aliases = {labels[ref]: ref for ref in (*observations, *(row.check_id for row in checks))}
    supplied = tuple(records)
    if branch is not None:
        # Reuse the exact director prefix. Append only the server's authoritative
        # view of this candidate and a temporary user task on the review branch.
        preview = [("本次待审候选", f"第 {version} 版，尚未结算。"), *proposed]
        if known:
            preview.append(("受众已有获知记录", "\n".join(known.values())))
        if semantic_push and notices:
            preview.append(("本轮检定申请与玩家决定", "\n".join(notices)))
        if materials:
            preview.append(("程序核对材料", "\n\n".join(materials.values())))
        messages = branch.closed(_sections(preview))
        if proposal.fact_summary is not None and fact_summary_prompt:
            prompt += "\n" + fact_summary_prompt
        task = "【临时审阅任务】只审阅刚提交的待审候选。只返回裁定 JSON，不调用工具。\n" + prompt
        messages.append({"role": "user", "content": task})
        return messages, exposure, aliases, supplied, labels
    if prior:
        active = "、".join(labels.get(ref, ref) for ref in (*observations, *materials)) or "仅有本轮语境"
        additions = "\n\n".join(line for ref, line in records.items() if ref not in prior.supplied_refs)
        candidate_description = (f"以下 F{version} 和本版全部 P{version} 正文为本次唯一待审候选。" if versioned_labels else
                                 "以下 F 和全部 P 正文为本次唯一待审候选。" if plain_labels else
                                 "以下 F1 和 P1 为本次唯一待审候选。")
        current = (("本次待审候选", f"第 {version} 版。{candidate_description}"
                   f"本版可引用：{active}。前版材料仅供对照。"),
                   ("新增证据与事实", additions or "本版沿用前文已给的相关证据。"), *proposed)
        appended = [*prior.messages, {"role": "assistant", "content": prior.feedback},
                    {"role": "user", "content": _sections(current)}]
        if max_chars is None or len(encoded(appended)) + len(encoded(())) <= max_chars:
            return appended, exposure, aliases, tuple(dict.fromkeys((*prior.supplied_refs, *records))), labels
        sections.append(("上一次审阅意见（供对照）", prior.feedback))
    if versioned_labels:
        sections.insert(0, ("本次待审候选", f"第 {version} 版。以下 F{version} 和本版全部 P{version} 正文为本次唯一待审候选。"))
    elif plain_labels:
        sections.insert(0, ("本次待审候选", f"第 {version} 版。以下 F 和全部 P 正文为本次唯一待审候选。"))
    if proposal.fact_summary is not None and fact_summary_prompt is not None:
        prompt += "\n" + fact_summary_prompt
    elif proposal.fact_summary is not None:
        prompt += ("\nF1 是供下轮续接的事实简述和可选场景转换。核对首次告知且后续有用的线索、说话者与受众、"
                   "实际检定结果是否如实记录。F1 中的人物称谓应符合调查员实际获知情况，省略尚未尝试的行动。"
                   "氛围和表演只需留在 P1。另列的程序操作仍须审阅。")
    # Only historical standalone callers supply a schema for display.
    if schema is not None:
        prompt += "\nJSON Schema:\n" + encoded(schema)
    messages = [{"role": "system", "content": prompt},
                {"role": "user", "content": _sections((*sections, *proposed))}]
    return messages, exposure, aliases, supplied, labels


def _sections(sections):
    return "\n\n".join(f"## {title}\n{body}" for title, body in sections)
