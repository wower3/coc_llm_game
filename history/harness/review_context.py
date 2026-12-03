"""Separate review projection; no Director work, rejected drafts or prior verdicts."""

from src_test.domain.game.review import VERIFIED_RULE_PROFILE
from src_test.domain.game.settlement import RecordOccurrence, ReviseProgress
from src_test.service.knowledge_projection import project_knowledge, public_information
from src_test.service.harness.model_messages import encoded
from src_test.service.harness.investigator_context import without_investigator_sheet
from src_test.service.harness.input_sections import check_line
from src_test.service.harness.compact_input import compact_packet
from src_test.service.harness.material_view import CATEGORIES, calculation_result, material_packet, name_for, names_from
from src_test.service.harness.review_items import render_candidate
from src_test.service.harness.semantic_view import check_view, fields, proposal_view, semantic_check, semantic_packet


def proposal_source_refs(context, proposal):
    """Resolve review reading hints from structured operations and authored events."""
    event_sources = {event.id:event.source_refs for event in context.scenario.definition.events}
    refs = [ref.id for ref in proposal.shared_evidence if ref.kind == "source_excerpt"]
    for step in proposal.steps:
        operation = step.value if isinstance(step, (RecordOccurrence, ReviseProgress)) else step
        refs.extend(ref.id for ref in getattr(operation, "evidence", ()) if ref.kind == "source_excerpt")
        if isinstance(step, RecordOccurrence):
            refs.extend(event_sources.get(step.value.definition_id, ()))
    hidden_refs = {check.request.hidden_rule for check in context.checks if check.request.hidden_rule}
    for rule in context.scenario.definition.hidden_checks:
        if rule.id in hidden_refs:
            refs.extend(rule.source_refs)
    return tuple(dict.fromkeys(refs))


def review_messages(frame, context, proposal, prompt, schema, *, visible=None, semantic_version=1, protect_actor_data=False):
    audience=set(c for d in proposal.disclosures for c in d.character_ids)
    audience.update(c for s in proposal.steps if s.kind=="grant_knowledge" for c in s.value.character_ids)
    known=[]
    grants = project_knowledge(session_id=context.session_id, release_id=context.release_id,
        bundle_hash=context.bundle_hash, state_version=context.progress.state_version,
        history=context.history, states=context.states)
    for grant in grants:
        recipients=tuple(c for c in grant.value.character_ids if c in audience)
        if recipients:
            known.append({**public_information(grant).model_dump(mode="json"), "character_ids":recipients})
    if semantic_version >= 5:
        names = names_from(frame)
        data = {"scoped_input": material_packet(frame, visible, separate_keeper_notes=semantic_version >= 7),
                "unapproved_settlement": render_candidate(proposal, names)}
        if context.checks:
            results = [calculation_result(check_view(check.model_dump(mode="json"))) for check in context.checks]
            if semantic_version >= 7:
                scoped = data["scoped_input"]
                scoped.pop("current_calculations_pending_settlement", None)
                refs = scoped.get("references", {})
                refs.pop("confirmed_checks", None)
                if not refs:
                    scoped.pop("references", None)
                data["本轮已执行的检定（可直接引用）"] = [check_line(result) for result in results]
            else:
                data["all_saved_checks"] = results
        if semantic_version >= 6:
            visibility = {check.request.hidden_rule: check.check_id for check in context.checks
                          if check.request.hidden_rule}
            notes = [f"{visibility[rule.id]} · 暗骰目的：{rule.purpose} · 核对触发：{rule.trigger} · "
                     f"玩家可知：{rule.player_view} · 原文：{'、'.join(rule.source_refs)}"
                     for rule in context.scenario.definition.hidden_checks if rule.id in visibility]
            if notes:
                data["hidden_roll_disclosure"] = notes
        if known:
            knowledge = []
            for row in known:
                categories = tuple(dict.fromkeys(source["category"] for source in row.get("source_categories", ())))
                recipients = "、".join(name_for(ref, names) for ref in row["character_ids"])
                line = f"{recipients}｜{CATEGORIES[row['category']]}｜{row['text']}"
                if categories and categories != (row["category"],):
                    line += f"〔来源：{'、'.join(CATEGORIES[category] for category in categories)}〕"
                knowledge.append(line)
            data["audience_knowledge"] = knowledge
        profile = VERIFIED_RULE_PROFILE
        gameplay = visible["runtime_confirmed"].get("gameplay_capabilities", {})
        if gameplay:
            rules = [profile["optional_gameplay_capabilities"][key] for key in ("rules", "review")]
            if "encounter_record_id" in gameplay:
                rules.append(profile["encounter_capability"])
            if gameplay.get("reward_policies"):
                rules.append(profile["reward_capability"])
            data["verified_rule_profile"] = "\n".join(rules)
        return [{"role":"system","content":prompt+"\nJSON Schema:\n"+encoded(schema)},
                {"role":"user","content":encoded(data)}]
    scoped = without_investigator_sheet(frame.data) if visible is None and protect_actor_data else frame.data
    data={"scoped_input":scoped,"unapproved_settlement":proposal.model_dump(mode="json"),
        "proposal_reference_semantics":{
            "pending_occurrence_ids":[s.value.event_id for s in proposal.steps if s.kind=='record_occurrence'],
            "pending_ids_may_link_disclosures_and_knowledge_within_this_proposal":True,
            "pending_ids_are_not_history_or_review_evidence":True,
            "current_command_supports_player_statements_not_world_truth":True},
        "all_saved_checks":[c.model_dump(mode="json") for c in context.checks],
        "audience_knowledge":known,"verified_rule_profile":VERIFIED_RULE_PROFILE,
        "state_entity_index":[{"namespace":s.namespace,"id":s.entity_id,"version":s.version} for s in context.states],
        "binding":{"request_hash":context.request_hash,"proposal_hash":proposal.content_hash,
            "release_id":context.release_id,"bundle_hash":context.bundle_hash}}
    if visible is not None:
        data["scoped_input"] = visible
        data["unapproved_settlement"] = proposal_view(data["unapproved_settlement"])
        data["all_saved_checks"] = [check_view(check) for check in data["all_saved_checks"]]
        data["audience_knowledge"] = [fields(row, "knowledge_id", "category", "text", "source_event_id",
                                             "source_event_ids", "source_categories", "character_ids", "context_basis")
                                      for row in known]
        data["proposal_reference_semantics"] = fields(data["proposal_reference_semantics"], "pending_occurrence_ids")
        data["state_entity_index"] = [fields(row, "namespace", "id") for row in data["state_entity_index"]]
        del data["binding"]
    if semantic_version >= 2:
        render = compact_packet if semantic_version >= 4 else semantic_packet
        data["scoped_input"] = render(frame, visible)
        del data["proposal_reference_semantics"], data["state_entity_index"]
        data["all_saved_checks"] = [semantic_check(check) for check in data["all_saved_checks"]]
        profile = VERIFIED_RULE_PROFILE
        rules = [
            "以真实计算和当前房间的已核验规则为依据。程序在通过审阅后统一应用全部计算效果一次。",
            "核对提案的适用条件、实际发生和玩家获知范围；取消操作不会产生成功或失败结果。",
            profile["instruction"],
        ]
        gameplay = visible["runtime_confirmed"].get("gameplay_capabilities", {})
        if gameplay:
            rules.extend((profile["optional_gameplay_capabilities"]["rules"],
                          profile["optional_gameplay_capabilities"]["review"]))
        if "encounter_record_id" in gameplay:
            rules.append(profile["encounter_capability"])
        if gameplay.get("reward_policies"):
            rules.append(profile["reward_capability"])
        data["verified_rule_profile"] = "\n".join(rules)
        if semantic_version >= 4:
            if gameplay:
                data["verified_rule_profile"] = "\n".join(rules[3:])
            else:
                del data["verified_rule_profile"]
    return [{"role":"system","content":prompt+"\nJSON Schema:\n"+encoded(schema)},
        {"role":"user","content":encoded(data)}]
