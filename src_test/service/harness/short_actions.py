"""Translate short model intents into the existing checked settlement operations."""

from typing import Annotated

from pydantic import Field, TypeAdapter

from src_test.domain.game.checks import Plan
from src_test.domain.game.contracts import ActionProposal, DirectorProposal, ProgressAssessment, RecordID
from src_test.domain.game.director import DirectorDraft
from src_test.domain.game.director_actions import ActionRejected
from src_test.domain.game.room_state import StateInvariantError, StateNotFound
from src_test.domain.game.settlement import Step
from src_test.domain.scenario.preparation import digest
from src_test.service.gameplay_service import NullMemory, StatePreview
from src_test.service.runtime_history import read_states

from .director_actions import update
from .director_exposure import Exposure
from .atomic_tools import ATOMIC_PREPARATIONS, BasicNPCCondition, StateValue, ValueRequest
from src_test.service import value_service
from .short_tools import (BriefSettlement, Event, PrepareState, ProposeTurn, SubmitBriefSettlement,
                          SubmitFinishedSceneSettlement, SubmitRoutedSceneSettlement, SubmitNamedBriefSettlement, SubmitSharedSettlement, SubmitTurnSettlement)
from .scene_names import resolve_scene_name


STEP = TypeAdapter(Step)
CHECK_PLAN = TypeAdapter(Plan)
ADVANCED = {
    "combat_check": {"combat_exchange", "advance_combat_round", "cause_sanity"},
    "resource_check": {"magic_spend", "claim_reward"},
}


def check_request(record, name, request, *, guided=False):
    if name == "check" and not guided and request.ref:
        if request.model_fields_set - {"ref"}:
            raise ActionRejected("check_ref_must_be_used_alone")
        saved = record.action_bindings.get(request.ref)
        if saved is None:
            raise ActionRejected("check_ref_not_found")
        args = {"action_key": request.ref, "plan": saved.plan.model_dump(mode="json"), "hidden": saved.hidden}
        if saved.opportunity_id:
            args["opportunity_id"] = saved.opportunity_id
        return "calculate_check", args
    if not request.goal:
        raise ActionRejected("check_needs_goal")
    if name in ADVANCED:
        if request.kind not in ADVANCED[name]:
            raise ActionRejected("operation_outside_skill")
        plan = {"kind": request.kind}
        if request.kind == "combat_exchange":
            plan.update(duel_id=request.target, initiator=request.initiator, attack=request.attack, response=request.response)
        elif request.kind == "cause_sanity":
            plan["cause_id"] = request.target
        elif request.kind == "claim_reward":
            plan["policy_id"] = request.target
        elif request.kind == "magic_spend":
            plan["points"] = request.points
    else:
        if sum(map(bool, (request.skill, request.attribute, request.luck, request.dice, request.san))) != 1:
            raise ActionRejected("choose_one_check_type")
        if request.dice:
            plan = {"kind": "dice", "expression": request.dice}
        elif request.san:
            plan = {"kind": "sanity", "success_loss": request.san[0], "failure_loss": request.san[1]}
        else:
            field = ("skill", request.skill) if request.skill else ("attribute", request.attribute) if request.attribute else ("luck", "luck")
            plan = {"kind": "percentile", "field": {"kind": field[0], "key": field[1]},
                    "difficulty": request.difficulty, "bonus": request.bonus, "penalty": request.penalty}
    ref = "try-" + digest(request.goal.casefold())[:24]
    if getattr(request, "pushed_from", None):
        ref = "try-" + digest([request.goal.casefold(), request.pushed_from])[:24]
    elif getattr(request, "push", False):
        ref = "try-" + digest([request.goal.casefold(), "push"])[:24]
    args = {"action_key": ref, "plan": plan, "hidden": False if guided else request.hidden}
    if name == "check" and request.opportunity:
        args["opportunity_id"] = request.opportunity
    return "request_check_confirmation" if not guided and request.confirm else "calculate_check", args


def guard_cancelled_plan(work, record, args):
    plan = CHECK_PLAN.validate_python(args["plan"])
    for saved in record.action_bindings.values():
        if (saved.plan != plan or saved.opportunity_id != args.get("opportunity_id")
                or not saved.confirmation_request_id):
            continue
        confirmation = work.confirmations.get(record.session_id, saved.confirmation_request_id)
        if confirmation is not None and confirmation.decision == "cancel":
            raise ActionRejected("check_plan_cancelled_this_turn")


def operation_ref(name, request, destination=None):
    parts = [name] if destination is None else [name, destination]
    return "op-" + digest([*parts, request.model_dump(mode="json")])[:24]


def prepare_value(scope, request, work, record):
    states = read_states(work, record.session_id, ("character","npc","world","inventory","gameplay"))
    preview = StatePreview(states)
    if isinstance(request, StateValue):
        # An old NPC key is an ID, never reinterpret it as a player or a display name.
        destination = ("world","current") if request.npc is None else next(
            (("npc", row.entity_id) for row in states if row.namespace == "npc" and row.entity_id == request.npc), None)
        request = ValueRequest(target=request.npc or "世界", field=request.key, operation="set",
                               value=request.value, reason="按发生记录调整状态", evidence=request.evidence)
    else:
        destination = value_service.target(states, record.character_id, request.target)
    if destination:
        slot = value_service.locate(preview, *destination, request.field)
        if slot is not None:
            value_service.authorize(preview, record.character_id, *destination)
            value_service.check_effects(destination[0], slot, work.checks.for_turn(record.session_id, record.turn_id))
            value_service.calculate(slot, request.operation, request.value)
            # Bind the exact record rather than looking up a display name again at commit.
            ref = operation_ref("modify_value", request, destination)
            scope.prepared[ref] = ("modify_value", (destination,request))
            return {"ref":ref, "status":"prepared_not_applied"}
    return {"status":"skipped", "applied":False, "reason":"no_record",
            "note":"没有对应数值记录。已跳过，无需重试或提交操作引用。"}


def prepare(scope, name, request):
    if isinstance(request, ValueRequest):
        raise ActionRejected("value_requires_room_context")
    if name in ATOMIC_PREPARATIONS and not isinstance(request, BasicNPCCondition):
        request = PrepareState.model_validate(request.state_arguments())
        name = "prepare_state"
    if (name == "prepare_state" and request.kind in {"transfer_cash", "advance_time", "transfer_quantity", "set_condition"}
            and not scope.gameplay):
        raise ActionRejected("room_gameplay_not_enabled")
    ref = operation_ref(name, request)
    scope.prepared[ref] = (name, request)
    return {"ref": ref, "status": "prepared_not_applied"}


def _evidence(refs, exposure, local):
    kinds = (("source_excerpt", exposure.source_excerpt_ids),
             ("check_result", exposure.check_ids), ("game_event", set(exposure.event_ids) | local))
    result = []
    for ref in refs:
        matches = [kind for kind, allowed in kinds if ref in allowed]
        if len(matches) != 1:
            raise ActionRejected("evidence_reference_not_read_or_ambiguous")
        result.append({"kind": matches[0], "id": ref})
    return result


def _has_numeric_value(value):
    if isinstance(value, dict):
        return any(_has_numeric_value(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_numeric_value(item) for item in value)
    return type(value) in (int, float)


def _state_step(request, preview, actor, evidence, ref):
    kind = request.kind
    args = {"kind": kind, "evidence": evidence}
    if kind == "move":
        return {**args, "kind": "move_character", "character_id": actor,
                "from_location_id": preview.character(actor).value.current.location_id, "to_location_id": request.location}
    if kind in ("transfer_item", "transfer_quantity"):
        item = preview.item(request.target).value
        args.update(item_id=request.target, expected_holder=item.holder, destination=request.destination)
        if kind == "transfer_quantity":
            args.update(expected_quantity=item.quantity, quantity=request.amount, new_item_id=request.alias or ref)
    elif kind == "transfer_cash":
        accounts = {account.id: account for account in preview.gameplay().value.accounts}
        if request.target not in accounts or request.to_account not in accounts:
            raise ActionRejected("unknown_cash_account")
        args.update(from_account=request.target, to_account=request.to_account, cents=request.amount,
                    expected_from_cents=accounts[request.target].cents, expected_to_cents=accounts[request.to_account].cents)
    elif kind == "advance_time":
        args.update(expected_elapsed=preview.world().value.elapsed_minutes, minutes=request.amount)
    elif kind == "set_condition":
        subject = request.subject
        if subject is None or subject.kind not in ("character", "npc"):
            raise ActionRejected("condition_needs_subject")
        value = preview.character(subject.id).value.current if subject.kind == "character" else preview.npc(subject.id).value
        args.update(subject=subject, condition=request.condition, expected_present=request.condition in value.conditions,
                    present=request.present, until_elapsed=request.until)
    elif kind == "update_npc":
        value = preview.npc(request.target).value
        args.update(npc_id=request.target,
                    location_id=request.location if "location" in request.model_fields_set else value.location_id,
                    conditions=request.conditions if request.conditions is not None else value.conditions,
                    variables=request.variables or {})
    elif kind == "update_world":
        args.update(add_location_ids=[request.location] if request.location else [],
                    elapsed_minutes=request.amount or 0, variables=request.variables or {})
    if kind in ("update_npc", "update_world") and request.variables:
        existing = value.variables if kind == "update_npc" else preview.world().value.variables
        for key, new in request.variables.items():
            if _has_numeric_value(existing.get(key)) or _has_numeric_value(new):
                raise ActionRejected("use_modify_value")
    return args


def _expand_settlement(request):
    settlement = request.settlement
    observation = settlement.observation
    separate_move = bool(settlement.move_evidence) and (
        not observation or set(settlement.move_evidence) != set(observation.evidence))
    events = []
    if observation:
        events.append(Event(kind="observation", **observation.model_dump(),
                            move_to=settlement.move_to if not separate_move else None))
    if separate_move:
        events.append(Event(kind="world_change", text=f"调查员移往 {settlement.move_to}。",
                            evidence=settlement.move_evidence, move_to=settlement.move_to))
    events.extend(Event.model_validate(item.model_dump()) if not isinstance(item, str) else item
                  for item in settlement.operations)
    return ProposeTurn(action=settlement.action, events=tuple(events), reply=request.reply, reply_from=request.reply_from)


class _SharedEvent(Event):
    evidence: Annotated[tuple[RecordID, ...], Field(max_length=64)]


def _expand_shared_settlement(request, shared, checks):
    settlement = request.settlement
    exact_checks = tuple(check.check_id for check in checks)
    common = tuple(ref["id"] for ref in shared) or exact_checks
    anchors = tuple(ref["id"] for ref in shared if ref["kind"] != "check_result")
    events = []
    if settlement.observation or settlement.move_to:
        if not common:
            raise ActionRejected("shared_evidence_required")
        events.append(_SharedEvent(kind="observation" if settlement.observation else "world_change",
            text=settlement.observation or f"调查员移往 {settlement.move_to}。",
            evidence=common, scenario_event=settlement.scenario_event, move_to=settlement.move_to))
    for operation in settlement.operations:
        if isinstance(operation, str):
            events.append(operation)
            continue
        evidence = common
        if operation.kind == "rule_result":
            check_id = operation.check_id or (exact_checks[0] if len(exact_checks) == 1 else None)
            if check_id not in exact_checks:
                raise ActionRejected("choose_executed_check_for_rule_result")
            evidence = (*anchors, check_id)
        if not evidence:
            raise ActionRejected("shared_evidence_required")
        events.append(_SharedEvent(**operation.model_dump(exclude={"check_id"}), evidence=evidence))
    return ProposeTurn(action=settlement.action, events=tuple(events), reply=request.reply)


def _shared_reply_sources(steps, shared):
    local = tuple(step["value"]["event_id"] for step in steps if step["kind"] == "record_occurrence")
    if local:
        return local
    references = [ref["id"] for ref in shared if ref["kind"] == "game_event"]
    for step in steps:
        if step["kind"] == "grant_knowledge":
            references.append(step["value"]["source_event_id"])
        value = step.get("value", step)
        references.extend(ref["id"] for ref in value.get("evidence", ()) if ref["kind"] == "game_event")
    return tuple(dict.fromkeys(references))


def _expand_brief_settlement(request, shared, checks, *, automatic=False):
    settlement = request.settlement
    check_ids = tuple(check.check_id for check in checks)
    evidence = tuple(ref["id"] for ref in shared) or check_ids
    if not automatic and (settlement.move_to or request.scenario_event) and not evidence:
        raise ActionRejected("shared_evidence_required")
    events = []
    if automatic or evidence:
        events.append(_SharedEvent(kind="observation", text=settlement.facts, evidence=() if automatic else evidence,
                                  scenario_event=request.scenario_event, move_to=settlement.move_to))
    if check_ids:
        events.append(_SharedEvent(kind="rule_result", text="本轮实际执行的规则检定见已保存结果。", evidence=check_ids))
    return ProposeTurn(action=settlement.facts[:200], events=(*events, *request.operations), reply=request.reply)


def propose(actions, work, frame, record, scope, request):
    action_label = None
    shared = None
    fact_summary = None
    # Preserve declarations before converting to the shorter movement form.
    ending_flag = getattr(getattr(request, "settlement", None), "ending_flag", 0) or 0
    combat = isinstance(request, SubmitFinishedSceneSettlement) and request.settlement.combat
    if combat and record.turn_id.startswith("post-combat-"):
        raise ActionRejected("combat_already_ended_wait_for_player")
    if combat and ending_flag:
        raise ActionRejected("combat_conflicts_with_ending")
    requested_scene_id = None
    actual_path = None
    if isinstance(request, SubmitFinishedSceneSettlement):
        from src_test.service.memory_service import MemoryReader
        from .scene_connections import read_connections, validate_destination
        from .scene_names import scene_name_catalog
        reader = MemoryReader(work, work.sessions.get(record.session_id))
        bundle = reader.release.bundle
        preview = StatePreview(read_states(work, record.session_id))
        locations = preview.world().value.location_ids
        origin = preview.character(record.character_id).value.current.location_id
        catalog = scene_name_catalog(bundle, locations)
        topology = read_connections(work, record.session_id, bundle, locations)
        if (topology.model_dump(mode="json") if topology else None) != frame.data.get("scene_connections"):
            raise ActionRejected("scene_connections_changed")
        target = resolve_scene_name(bundle, locations, request.settlement.scene_after,
                                    candidates=tuple(item[0] for item in catalog.values()), field="scene_after")
        if combat:
            from ..combat_handoff import validate_player
            validate_player(preview.character(record.character_id).value)
        if combat and target != origin:
            raise ActionRejected("combat_requires_same_scene")
        requested_scene_id = target
        if isinstance(request, SubmitRoutedSceneSettlement):
            from .scene_routes import selected_path
            actual_path = selected_path(work, frame, record, request, reader, origin, target, topology, catalog)
        else:
            validate_destination(topology, origin, target, catalog)
        request = SubmitBriefSettlement(**{**request.model_dump(), "settlement":
            BriefSettlement(facts=request.settlement.facts, move_to=target if target != origin else None)})
    if isinstance(request, SubmitNamedBriefSettlement):
        target = request.settlement.move_to
        if target is not None:
            from src_test.service.memory_service import MemoryReader
            session = work.sessions.get(record.session_id)
            bundle = MemoryReader(work, session).release.bundle
            world = StatePreview(read_states(work, record.session_id)).world().value
            choices = frame.data.get("room_material_directory", {}).get("scene_names", ())
            target = resolve_scene_name(bundle, world.location_ids, target, candidates=choices)
        request = SubmitBriefSettlement(**{**request.model_dump(), "settlement":
            BriefSettlement(facts=request.settlement.facts, move_to=target)})
    if isinstance(request, SubmitTurnSettlement):
        action_label = request.settlement.action
        request = _expand_settlement(request)
    elif isinstance(request, SubmitSharedSettlement):
        action_label = request.settlement.action
        shared = tuple(_evidence(dict.fromkeys(request.evidence), record.exposure, set()))
        request = _expand_shared_settlement(request, shared, work.checks.for_turn(record.session_id, record.turn_id))
    elif isinstance(request, SubmitBriefSettlement):
        fact_summary = request.settlement.facts
        automatic = getattr(scope, "auto_bind", False)
        shared = () if automatic else tuple(_evidence(dict.fromkeys(request.evidence), record.exposure, set()))
        request = _expand_brief_settlement(request, shared, work.checks.for_turn(record.session_id, record.turn_id),
                                           automatic=automatic)
    phase = frame.data["runtime_confirmed"]["progress"].get("confirmed_phase_id")
    actor = record.character_id
    steps, disclosures, local = [], [], set()
    progress = None
    preview = None
    if len({ref for ref in request.events if isinstance(ref, str)}) != sum(isinstance(ref, str) for ref in request.events):
        raise ActionRejected("duplicate_prepared_operation")
    try:
        for i, part in enumerate(request.events, 1):
            if isinstance(part, Event):
                alias = f"e{i}"
                evidence = _evidence(part.evidence, record.exposure, local)
                if not frame.data.get("scene_mode") and part.scenario_event and "critical_progress_check" not in scope.loaded and any(
                        row["id"] == part.scenario_event and row.get("critical")
                        for row in frame.data["scenario_guide_not_history"]["event_index"]):
                    raise ActionRejected("load_critical_progress_check_first")
                steps.append({"kind": "record_occurrence", "value": {
                    "event_id": alias, "category": part.kind, "description": part.text,
                    "entity_ids": part.entities, "definition_id": part.scenario_event, "evidence": evidence,
                }})
                local.add(alias)
                if part.move_to:
                    if not scope.atomic and part.move_to not in record.exposure.entity_ids:
                        raise ActionRejected("move_location_not_read")
                    if preview is None:
                        preview = StatePreview(read_states(work, record.session_id))
                    if scope.atomic and part.move_to not in preview.world().value.location_ids:
                        raise ActionRejected("move_location_not_established")
                    for destination in (actual_path[1:] if actual_path is not None else (part.move_to,)):
                        step = STEP.validate_python({"kind":"move_character", "character_id":actor,
                            "from_location_id":preview.character(actor).value.current.location_id,
                            "to_location_id":destination, "evidence":[{"kind":"game_event","id":alias}]})
                        actions.settlements._apply_step(preview, NullMemory(), step)
                        steps.append(step.model_dump(mode="json"))
                continue
            if part not in scope.prepared:
                raise ActionRejected("prepared_operation_not_available")
            name, intent = scope.prepared[part]
            if name == "modify_value":
                destination, change = intent
                if preview is None:
                    preview = StatePreview(read_states(work, record.session_id))
                evidence = _evidence(change.evidence, record.exposure, local)
                step = value_service.plan(preview, *destination, change, evidence,
                                          work.checks.for_turn(record.session_id,record.turn_id))
                actions.settlements._apply_step(preview, NullMemory(), step)
                steps.append(step.model_dump(mode="json"))
                continue
            evidence = _evidence(intent.evidence, record.exposure, local)
            if isinstance(intent, BasicNPCCondition):
                if preview is None:
                    preview = StatePreview(read_states(work, record.session_id))
                intent = PrepareState.model_validate(intent.state_arguments(preview))
            if name == "prepare_progress":
                if frame.data.get("scene_mode"):
                    raise ActionRejected("scene_mode_has_no_phase_revisions")
                if progress is not None:
                    raise ActionRejected("choose_one_progress_change")
                progress = (intent, evidence)
                steps.append({"kind": "revise_progress", "value": {"revision_id": part, "phase_id": intent.phase,
                    "rationale": intent.reason, "evidence": evidence, "open_questions": intent.open_questions}})
            elif intent.kind in ("grant_knowledge", "disclosure"):
                sources = [ref["id"] for ref in evidence if ref["kind"] == "game_event"]
                audience = intent.audience or (actor,)
                if not sources or len(sources) != len(evidence) or not intent.text:
                    raise ActionRejected("audience_operation_needs_text_and_events")
                if intent.kind == "disclosure":
                    if scope.single_reply:
                        raise ActionRejected("single_player_reply")
                    disclosures.append({"text": intent.text, "character_ids": audience, "source_event_ids": sources})
                else:
                    if len(sources) != 1:
                        raise ActionRejected("knowledge_needs_one_event")
                    steps.append({"kind": "grant_knowledge", "value": {"knowledge_id": part, "source_event_id": sources[0],
                        "disclosed_text": intent.text, "character_ids": audience}})
            else:
                if preview is None:
                    preview = StatePreview(read_states(work, record.session_id))
                step = STEP.validate_python(_state_step(intent, preview, actor, evidence, part))
                actions.settlements._apply_step(preview, NullMemory(), step)
                steps.append(step.model_dump(mode="json"))
    except (StateNotFound, StateInvariantError):
        raise ActionRejected("prepared_state_record_unavailable") from None
    if requested_scene_id is not None:
        end = origin
        for step in steps:
            if step["kind"] == "move_character" and step["character_id"] == actor:
                validate_destination(topology, end, step["to_location_id"], catalog)
                end = step["to_location_id"]
        if end != requested_scene_id:
            from .scene_names import SceneNameRejected
            raise SceneNameRejected("scene_after_operation_mismatch",
                "本次提案未应用：预备操作后的实际位置与scene_after不一致。请同步修正结束场景、操作、事实和正文。")
        if actual_path is not None:
            moves = [(s["from_location_id"], s["to_location_id"]) for s in steps
                     if s["kind"] == "move_character" and s["character_id"] == actor]
            if moves != list(zip(actual_path, actual_path[1:])):
                raise ActionRejected("scene_route_operation_mismatch")
    if steps or disclosures or request.reply_from:
        from .case_status import case_closed
        if case_closed(work, record.session_id):
            raise ActionRejected("case_already_closed")
        refs = _shared_reply_sources(steps, shared) if shared is not None else request.reply_from
        if not refs and len(local) == 1:
            refs = tuple(local)
        if not refs:
            raise ActionRejected("reply_needs_source_events")
        disclosures.insert(0, {"text": request.reply, "character_ids": [actor], "source_event_ids": refs})
        updated, _ = actions.invoke_in(work, frame, record, "propose_settlement",
            {"steps": steps, "disclosures": disclosures}, action_label=action_label,
            shared_evidence=shared or (), fact_summary=fact_summary, ending_flag=ending_flag, combat=combat)
    else:
        updated, _ = actions.invoke_in(work, frame, record, "propose_reply",
            {"text": request.reply}, action_label=action_label, shared_evidence=shared or (), fact_summary=fact_summary)
    if actual_path is not None:
        updated = update(updated, staged_proposal=updated.staged_proposal.model_copy(update={"scene_path": actual_path}))
    if frame.data.get("scene_mode"):
        from src_test.domain.game.director import SceneDirectorDraft
        draft = SceneDirectorDraft(proposal=DirectorProposal(action=ActionProposal(kind="custom",approach=request.action),
                                                             proposed_disclosure=request.reply))
        if Exposure.from_record(record.exposure).validate(draft,frame) or actions.final_paths(updated,draft,frame):
            raise ActionRejected("scene_proposal_evidence_mismatch")
        from ..combat_handoff import capture_context
        return update(updated, combat_context=capture_context(frame, record) if combat else None,
                      status="draft_ready",attempt_id=None,active_call_id=None,draft=draft,validation_paths=()), {"status":"pending_independent_review"}
    assessment = ProgressAssessment(confirmed_phase_id=phase, current_step_summary=request.action,
        assessment=("correct_drift" if progress[0].correct_drift else "propose_transition") if progress else "continue_current",
        suggested_phase_id=progress[0].phase if progress else None,
        source_excerpt_ids=tuple(dict.fromkeys(ref["id"] for ref in progress[1] if ref["kind"] == "source_excerpt")) if progress else (),
        supporting_event_ids=tuple(dict.fromkeys(ref["id"] for ref in progress[1]
            if ref["kind"] == "game_event" and ref["id"] in record.exposure.event_ids)) if progress else (),
        explanation=progress[0].reason if progress else "本轮未提出阶段变更。")
    draft = DirectorDraft(assessment=assessment, proposal=DirectorProposal(
        action=ActionProposal(kind="custom", approach=request.action), proposed_disclosure=request.reply))
    if Exposure.from_record(record.exposure).validate(draft, frame) or actions.final_paths(updated, draft, frame):
        raise ActionRejected("compact_proposal_assessment_mismatch")
    return update(updated, status="draft_ready", attempt_id=None, active_call_id=None, draft=draft,
                  validation_paths=()), {"status": "pending_independent_review"}
