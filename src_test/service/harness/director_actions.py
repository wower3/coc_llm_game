"""Finite rule capabilities and unapproved proposals; no model SQL or files."""

from pydantic import TypeAdapter

from src_test.domain.game.access import Principal
from src_test.domain.game.checks import CheckRequest
from src_test.domain.game.contracts import DefinitionID, DirectorProposal
from src_test.domain.game.director import DirectorConclusion, DirectorDraft, DirectorRun
from src_test.domain.game.director_actions import ACTION_QUERIES, ActionRejected
from src_test.domain.game.settlement import SettlementProposal
from src_test.domain.scenario.preparation import digest
from src_test.service.check_service import CheckService
from src_test.service.confirmed_rolls import AwaitRoll, ConfirmedRolls, RollWork, TurnRolls, confirmation_binding
from src_test.service.settlement_service import SettlementService
from src_test.service.turn_service import TurnService
from .director_exposure import Exposure
from .semantic_view import rule_description
from .check_explanations import cancelled_result, confirmation_prompt, mark_push, validate_push


def update(record, **changes):
    return DirectorRun.model_validate({**record.model_dump(), **changes})


def scoped_id(kind, frame, alias):
    return kind + "-" + digest([frame.binding.session_id, frame.binding.turn_id, alias])


class DirectorActions:
    def __init__(self, work_factory, *, checks=None):
        self.checks = checks or CheckService(work_factory)
        self.turns = TurnService(work_factory)
        self.settlements = SettlementService(work_factory)

    def _saved_result(self, record, check):
        if check is None:
            return record, {"status": "cancelled"}
        exposure = Exposure.from_record(record.exposure)
        exposure.add("check_ids", check.check_id)
        return update(record, exposure=exposure.record(), staged_proposal=None), {
            "calculation": check.model_dump(mode="json")}

    @staticmethod
    def _guard_roll_policy(work, turn, operations, request):
        for operation in operations:
            prior = operation.request
            if prior.plan != request.plan or not request.hidden and prior.opportunity_id != request.opportunity_id:
                continue
            if request.hidden or operation.cancelled and prior.action_id != request.action_id:
                raise ActionRejected("check_plan_already_bound_to_public_confirmation")
        if not request.hidden and any(check.request.hidden and check.request.plan == request.plan
                                      for check in work.checks.for_turn(turn.session_id, turn.turn_id)):
            raise ActionRejected("check_plan_already_resolved_as_hidden")

    def guided_in(self, work, frame, record, arguments, *, explanation=None, required=False, enforce_required=False):
        query = ACTION_QUERIES["calculate_check"].model_validate(arguments)
        turn = work.turns.get(frame.binding.session_id, frame.binding.turn_id)
        request = CheckRequest(action_id=scoped_id("action", frame, query.action_key), plan=query.plan,
                               opportunity_id=query.opportunity_id)
        return self._run_guided_in(work, turn, record, request, explanation=explanation,
                                   required=required, enforce_required=enforce_required)

    def resume_guided_in(self, work, frame, record):
        return self.resume_guided_result_in(work, frame, record)[0]

    def resume_guided_result_in(self, work, frame, record):
        turn = work.turns.get(frame.binding.session_id, frame.binding.turn_id)
        _, state = TurnRolls.read(work, turn)
        operation = next((item for item in state.operations if item.request.action_id == record.pending_roll_id), None)
        if operation is None or operation.finished:
            raise ActionRejected("saved_roll_work_missing")
        return self._run_guided_in(work, turn, record, operation.request)

    def _run_guided_in(self, work, turn, record, request, *, explanation=None, required=None, enforce_required=None):
        row, state = TurnRolls.read(work, turn, for_update=True)
        self._guard_roll_policy(work, turn, state.operations, request)
        operations = {item.request.action_id: item for item in state.operations}
        saved = operations.get(request.action_id, RollWork(request=request, explanation=explanation,
            required=False if required is None else required,
            enforce_required=False if enforce_required is None else enforce_required))
        if saved.request != request:
            raise ActionRejected("action_key_already_bound_to_other_input")
        if explanation is not None and saved.explanation != explanation:
            raise ActionRejected("check_explanation_already_bound")
        if ((required is not None and saved.required != required)
                or (enforce_required is not None and saved.enforce_required != enforce_required)):
            raise ActionRejected("check_confirmation_policy_already_bound")
        explanation = saved.explanation
        validate_push(work, turn, record, request, explanation)
        if saved.finished:
            check = work.checks.by_action(turn.session_id, turn.turn_id, request.action_id)
            return self._saved_result(record, check) if check is not None else (record, cancelled_result(explanation))
        control = ConfirmedRolls(work, turn, saved)
        label = rule_description(request.plan.model_dump(mode="json"))
        try:
            check = self.checks.resolve_in(work, turn.session_id, turn.turn_id,
                execution_id=turn.execution_id, expected_revision=turn.revision,
                request=request, rolls=control, label=label)
        except AwaitRoll as pause:
            confirmation = self.turns.request_confirmation_in(work, turn.session_id, turn.turn_id,
                execution_id=turn.execution_id, expected_revision=turn.revision,
                public_prompt=confirmation_prompt(pause.label, explanation, required=pause.required),
                required=pause.required,
                private_payload={**confirmation_binding(request), "check_step": pause.step,
                                 "rule_description": pause.label,
                                 **({"check_explanation": explanation.model_dump(mode="json")} if explanation else {})})
            saved = saved.model_copy(update={"confirmations": {**saved.confirmations, pause.step: confirmation.request_id}})
            updated = update(record, status="waiting_input", attempt_id=None, active_call_id=None,
                             pending_roll_id=request.action_id, staged_proposal=None)
            result = {"status": "waiting_input"}
        else:
            saved = saved.model_copy(update={"finished": True})
            updated, result = self._saved_result(update(record, pending_roll_id=None), check)
            if check is None:
                result = cancelled_result(explanation)
            mark_push(work, turn, request, explanation, check)
        operations[request.action_id] = saved.model_copy(update={
            "outcomes": control.outcomes, "views": tuple(control.views), "cancelled": control.cancelled,
        })
        value = TurnRolls(operations=tuple(operations.values()))
        work.states.put(turn.session_id, "director", TurnRolls.key(turn.turn_id), value.model_dump(mode="json"),
                        expected_version=row.version if row else None)
        return updated, result

    def hidden_in(self, work, frame, record, rule_id):
        turn = work.turns.get(frame.binding.session_id, frame.binding.turn_id)
        session = work.sessions.lock(turn.session_id)
        rule = self.checks.hidden_rule(work, session, rule_id)
        request = CheckRequest(action_id=scoped_id("hidden", frame, rule_id), plan=rule.plan,
                               hidden=True, hidden_rule=rule_id)
        _, state = TurnRolls.read(work, turn)
        self._guard_roll_policy(work, turn, state.operations, request)
        if any(check.request.plan == request.plan and not check.request.hidden
               for check in work.checks.for_turn(turn.session_id, turn.turn_id)):
            raise ActionRejected("check_plan_already_resolved_as_public")
        check = self.checks.resolve_in(work, turn.session_id, turn.turn_id,
            execution_id=turn.execution_id, expected_revision=turn.revision, request=request)
        return self._saved_result(record, check)

    @staticmethod
    def tool_specs():
        descriptions = {
            "calculate_check": "请求真实规则计算；同一行动必须复用 action_key。结果先保存、资源待审结算，不是剧情成功。",
            "request_check_confirmation": "请求玩家确认一项绑定规则操作并暂停；不接收自由旁白，玩家取消不能当作成功。",
            "propose_settlement": "保存待审有序操作与披露。新记录 ID 使用局部别名，程序分配真实 ID；此工具不提交世界变化。",
            "propose_reply": "保存仅依据当前回合的解释、复盘或澄清回复，无新世界发生、无检定应用。仍须独立审阅，不能直接输出秘密或 NPC 新行为。受众由服务器固定为当前角色。",
        }
        return tuple({"name": name, "description": descriptions[name], "parameters": cls.model_json_schema()}
            for name, cls in ACTION_QUERIES.items())

    def invoke_in(self, work, frame, record, name, arguments, *, action_label=None, shared_evidence=(),
                  fact_summary=None, ending_flag=0, combat=False):
        query = ACTION_QUERIES[name].model_validate(arguments)
        turn = work.turns.get(frame.binding.session_id, frame.binding.turn_id)
        if name == "propose_settlement":
            return self._propose(work, frame, record, turn, query, action_label=action_label,
                                 shared_evidence=shared_evidence, fact_summary=fact_summary,
                                 ending_flag=ending_flag, combat=combat)
        if name == "propose_reply":
            return self._reply_proposal(work, frame, record, turn, query, action_label=action_label,
                                        shared_evidence=shared_evidence, fact_summary=fact_summary)
        action_id = scoped_id("action", frame, query.action_key)
        previous = record.action_bindings.get(query.action_key)
        request = CheckRequest(action_id=action_id, plan=query.plan, hidden=query.hidden,
            confirmation_request_id=previous.confirmation_request_id if previous else None,
            opportunity_id=query.opportunity_id)
        if previous is not None and request != previous:
            raise ActionRejected("action_key_already_bound_to_other_input")
        bindings = {**record.action_bindings, query.action_key: request}
        if name == "request_check_confirmation":
            if previous and previous.confirmation_request_id:
                saved = work.confirmations.get(turn.session_id, previous.confirmation_request_id)
                if saved is None:raise ActionRejected("bound_confirmation_missing")
                return record, {"confirmation_request_id": saved.request_id,
                    "decision": saved.decision, "not_a_rule_result": True}
            if work.checks.by_action(turn.session_id, turn.turn_id, action_id):
                raise ActionRejected("calculation_already_recorded")
            prompts = {"dice": "是否执行本次掷骰？", "percentile": "是否进行本次能力或技能检定？",
                "sanity": "是否进行本次理智检定？", "magic_spend": "是否消耗本次所需的魔法值？",
                "combat_exchange": "是否结算这次战斗交锋？", "cause_sanity": "是否结算这次理智影响？",
                "advance_combat_round": "是否推进一个战斗轮？", "claim_reward": "是否结算已具备资格的奖励？"}
            prompt = "是否继续本次行动？" if query.hidden else prompts[query.plan.kind]
            if query.plan.kind == "magic_spend" and not query.hidden:
                prompt = f"是否消耗 {query.plan.points} 点魔法值？"
            confirmation = self.turns.request_confirmation_in(work, turn.session_id, turn.turn_id,
                execution_id=turn.execution_id, expected_revision=turn.revision, public_prompt=prompt,
                private_payload={**confirmation_binding(request),
                                 "rule_description":rule_description(request.plan.model_dump(mode="json"))})
            bindings[query.action_key] = request.model_copy(update={"confirmation_request_id": confirmation.request_id})
            return update(record, status="waiting_input", attempt_id=None, active_call_id=None,
                action_bindings=bindings, staged_proposal=None), {"confirmation_request_id": confirmation.request_id,
                    "status": "waiting_input", "not_a_rule_result": True}
        check = self.checks.resolve_in(work, turn.session_id, turn.turn_id,
            execution_id=turn.execution_id, expected_revision=turn.revision, request=request)
        exposure = Exposure.from_record(record.exposure)
        exposure.add("check_ids", check.check_id)
        prepared=record.staged_proposal
        if prepared is not None and check.check_id not in prepared.check_ids:prepared=None
        return update(record, action_bindings=bindings, exposure=exposure.record(), staged_proposal=prepared), {
            "calculation": check.model_dump(mode="json"), "world_effect_applied": False}

    def _propose(self, work, frame, record, turn, query, *, action_label=None, shared_evidence=(),
                 fact_summary=None, ending_flag=0, combat=False):
        aliases, knowledge = {}, {}
        for step in query.steps:
            kind = step.kind
            if kind in ("record_occurrence", "revise_progress"):
                alias = step.value.event_id if kind == "record_occurrence" else step.value.revision_id
                TypeAdapter(DefinitionID).validate_python(alias)
                if alias in aliases or alias in record.exposure.event_ids:
                    raise ActionRejected("duplicate_or_shadowing_operation_alias")
                aliases[alias] = scoped_id("occurrence" if kind == "record_occurrence" else "progress", frame, alias)
            elif kind == "grant_knowledge":
                alias = step.value.knowledge_id
                TypeAdapter(DefinitionID).validate_python(alias)
                if alias in knowledge:raise ActionRejected("duplicate_knowledge_alias")
                knowledge[alias] = scoped_id("knowledge", frame, alias)
        new_occurrences = {step.value.event_id for step in query.steps if step.kind == "record_occurrence"}
        def occurrence_ref(ref):
            if ref in aliases:
                if ref not in new_occurrences:raise ActionRejected("progress_audit_is_not_occurrence")
                return aliases[ref]
            if ref not in record.exposure.event_ids:raise ActionRejected("occurrence_reference_not_read")
            return ref
        def evidence(refs):
            values = []
            for ref in refs:
                value = ref.model_dump(mode="json")
                if ref.kind == "game_event":value["id"] = occurrence_ref(ref.id)
                else:
                    provided = record.exposure.source_excerpt_ids if ref.kind == "source_excerpt" else record.exposure.check_ids
                    if ref.id not in provided:raise ActionRejected("evidence_reference_not_read")
                values.append(value)
            return values
        steps = []
        inventory_aliases={}
        for step in query.steps:
            value = step.model_dump(mode="json")
            if step.kind in ("record_occurrence", "revise_progress"):
                node = value["value"]
                key = "event_id" if step.kind == "record_occurrence" else "revision_id"
                node[key] = aliases[node[key]]
                node["evidence"] = evidence(step.value.evidence)
                if step.kind == "record_occurrence":
                    if not set(step.value.entity_ids) <= set(record.exposure.entity_ids):
                        raise ActionRejected("entity_definition_not_provided")
                    if step.value.definition_id and step.value.definition_id not in record.exposure.event_definition_ids:
                        raise ActionRejected("event_definition_not_provided")
                elif step.value.phase_id not in record.exposure.phase_ids:
                    raise ActionRejected("phase_definition_not_provided")
            elif step.kind == "grant_knowledge":
                value["value"]["knowledge_id"] = knowledge[step.value.knowledge_id]
                value["value"]["source_event_id"] = occurrence_ref(step.value.source_event_id)
            else:
                value["evidence"] = evidence(step.evidence)
                if step.kind in ('transfer_item','transfer_quantity'):
                    value['item_id']=inventory_aliases.get(step.item_id,step.item_id)
                if step.kind == 'transfer_quantity':
                    TypeAdapter(DefinitionID).validate_python(step.new_item_id)
                    if step.new_item_id in inventory_aliases or work.states.get(turn.session_id,'inventory',step.new_item_id):
                        raise ActionRejected('duplicate_or_shadowing_inventory_alias')
                    value['new_item_id']=scoped_id('inventory',frame,step.new_item_id)
                    inventory_aliases[step.new_item_id]=value['new_item_id']
            steps.append(value)
        disclosures = [{**d.model_dump(mode="json"), "source_event_ids": [occurrence_ref(i) for i in d.source_event_ids]}
            for d in query.disclosures]
        proposal = SettlementProposal(proposal_id=scoped_id("proposal", frame, "settlement"),
            expected_state_version=frame.binding.state_version,
            check_ids=tuple(c.check_id for c in work.checks.for_turn(turn.session_id, turn.turn_id)),
            steps=steps, disclosures=disclosures, action_label=action_label, shared_evidence=shared_evidence,
            investigator_value_evidence=record.investigator_value_evidence, fact_summary=fact_summary,
            ending_flag=int(ending_flag or 0), combat=combat)
        self.settlements._prepare(work, Principal(user_id=turn.user_id), turn.session_id, turn.turn_id,
            turn.execution_id, turn.revision, proposal)
        return update(record, staged_proposal=proposal), {"status": "unapproved_proposal_saved",
            "proposal_hash": proposal.content_hash, "operation_ids": aliases, "knowledge_ids": knowledge,
            "all_saved_checks_included": len(proposal.check_ids), "world_written": False,
            "lifecycle":"pending_independent_review_not_history",
            "pending_ids_are_not_supporting_event_ids":True,
            "next_step":"输出 DirectorConclusion，引用本 proposal_hash；不要重复抄写待审事实或把 operation_ids 当已发生历史。"}

    def _reply_proposal(self, work, frame, record, turn, query, *, action_label=None, shared_evidence=(), fact_summary=None):
        proposal = SettlementProposal(proposal_id=scoped_id("proposal", frame, "settlement"),
            expected_state_version=frame.binding.state_version,
            action_label=action_label, shared_evidence=shared_evidence,
            investigator_value_evidence=record.investigator_value_evidence,
            fact_summary=fact_summary,
            disclosures=({"text":query.text,"character_ids":[turn.character_id],
                          "source_event_ids":[],"context_basis":"current_turn"},))
        self.settlements._prepare(work,Principal(user_id=turn.user_id),turn.session_id,turn.turn_id,
                                  turn.execution_id,turn.revision,proposal)
        return update(record,staged_proposal=proposal), {"status":"unapproved_reply_saved",
            "proposal_hash":proposal.content_hash,"lifecycle":"pending_independent_review_not_history",
            "world_written":False,"new_occurrences":0,
            "next_step":"输出 DirectorConclusion 并引用本 proposal_hash；supporting_event_ids 只能来自已读的已发生记录，初始可为空。"}

    @staticmethod
    def conclusion(record, value):
        if "staged_proposal_hash" not in value:
            draft=DirectorDraft.model_validate(value)
            if record.review_feedback is not None and record.staged_proposal is None:
                return None, ("conclusion.needs_prepared_reply_or_settlement",)
            return draft, ()
        conclusion = DirectorConclusion.model_validate(value)
        if record.staged_proposal is None:
            return None, ("conclusion.needs_prepared_reply_or_settlement",)
        if conclusion.staged_proposal_hash != record.staged_proposal.content_hash:
            return None, ("conclusion.staged_proposal_hash_mismatch",)
        text = "\n\n".join(d.text for d in record.staged_proposal.disclosures) or "本轮没有披露候选，仍待独立审阅。"
        return DirectorDraft(assessment=conclusion.assessment,
            proposal=DirectorProposal(action=conclusion.action,proposed_disclosure=text),
            rule_considerations=conclusion.rule_considerations), ()

    @staticmethod
    def final_paths(record, draft, frame):
        if record.staged_proposal is None:return ()  # Legacy internal drafts remain read-only.
        if frame.data.get("scene_mode"):
            return ("scene_mode_has_no_phase_revisions",) if any(s.kind == "revise_progress" for s in record.staged_proposal.steps) else ()
        current = frame.data["runtime_confirmed"]["progress"]["confirmed_phase_id"]
        revisions = [s.value.phase_id for s in record.staged_proposal.steps if s.kind == "revise_progress"]
        target = revisions[-1] if revisions else current
        expected = draft.assessment.suggested_phase_id if draft.assessment.assessment in (
            "propose_transition", "correct_drift") else current
        if target != expected:return ("staged_proposal.phase_assessment_mismatch",)
        if draft.proposal.progress and draft.proposal.progress.phase_id != target:
            return ("staged_proposal.progress_summary_mismatch",)
        return ()
