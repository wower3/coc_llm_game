"""Bounded native read-tool loop. Durable work never becomes game truth here."""
import json
import math
from uuid import uuid4
from pydantic import ValidationError
from src_test.domain.game.access import AccessDenied
from src_test.domain.game.context import ContextBudgetExceeded, ContextError
from src_test.domain.game.director import DirectorBusy, DirectorConflict, DirectorConclusion, DirectorDraft, DirectorLimits, DirectorModelError, DirectorModelUnavailable, DirectorProfile, DirectorProtocolError, DirectorRun, DirectorTrace
from src_test.domain.game.director_actions import ActionRejected
from src_test.domain.game.checks import CheckConflict, PercentileTargetUnavailable, UnsupportedRule
from src_test.domain.game.settlement import InvestigatorValueEvidence, SettlementConflict
from src_test.domain.game.runtime_budget import used
from src_test.domain.game.memory import MemoryConflict
from src_test.domain.game.settlement import ConstraintViolation
from src_test.domain.game.storage import VersionConflict
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobService
from src_test.service.confirmed_rolls import RollExplanation
from . import prompt_source, versions
from .atomic_tools import ATOMIC_PREPARATIONS, RESOURCE_ACTIONS
from .confirmation_prefix import ConfirmationPrefix, ConfirmationPrefixes, confirmation_signature
from .context_manager import ContextManager
from .model_messages import assistant_message, encoded, validated_reply
from .input_sections import check_line, director_input, review_notice
from .tool_feedback import director_validation_feedback, invalid_arguments, revision_feedback
from .investigator_context import invoke_model_read, without_investigator_sheet
from .compact_input import compact_view
from .material_view import brief_turn_history, calculation_result, material_packet, names_from, read_material
from .review_items import render_revision
from .short_actions import check_request, guard_cancelled_plan, prepare, propose
from .scene_names import SceneNameRejected
from .short_tools import AGENT_CHECK_TOOL, MARKDOWN_FINISHED_SCENE_TOOL, ROUTED_SCENE_TOOLS, INVESTIGATOR_VALUE_TOOL, EXPLAINED_CHECK_TOOL, REQUIRED_CHECK_TOOL, ResourceParameters, TurnTools, specs
from .skill_packages import SCRIPT_SKILL_ROOT
from src_test.domain.game.capabilities import GameplayError
from .director_exposure import Exposure
from .event_references import project_event_references, resolve_event_references
from .semantic_view import check_view, director_view, fields, proposal_view, semantic_query_view

def work_id(turn_id):
    return 'director-' + digest(turn_id)

def changed(record, **values):
    return DirectorRun.model_validate({**record.model_dump(), **values})

def terminal(record, status, code, *, draft=None):
    return changed(record, status=status, error_code=code, draft=draft, attempt_id=None, active_call_id=None)

class DirectorRunner:

    def __init__(self, work_factory, model, *, contexts=None, limits=None, actions=None, runtime_budget=None, semantic_view=True, semantic_version=versions.CURRENT_DIRECTOR_VERSION, reuse_confirmation_prefix=True, mount_runtime_knowledge=True, mount_memory=True, mount_knowledge_sharing=True, direct_investigator_value=False):
        versions.require_current_version(semantic_version)
        if not semantic_view:
            raise ValueError('Only the current scene Director is supported')
        from .runtime_budget import RuntimeBudget
        from .memory_script import MEMORY_SCRIPT
        from .script_capabilities import ScriptRegistry
        self.work_factory, self.model = (work_factory, model)
        self.contexts = contexts or ContextManager(work_factory)
        self.actions = actions
        self.action_names = {tool['name'] for tool in actions.tool_specs()} if actions else set()
        self.limits = DirectorLimits.model_validate((limits or DirectorLimits()).model_dump())
        self.runtime_budget = runtime_budget or RuntimeBudget()
        self.semantic_view, self.semantic_version = (True, versions.CURRENT_DIRECTOR_VERSION)
        self.tool_contracts_v2 = self.protect_actor_data = True
        self.mount_runtime_knowledge, self.mount_memory = (mount_runtime_knowledge, mount_memory)
        self.mount_knowledge_sharing, self.direct_investigator_value = (mount_knowledge_sharing, direct_investigator_value)
        self.context_prompt = self.contexts.prompt_text
        frozen = prompt_source.snapshot().director
        variant = prompt_source.director_variant(mounts=(mount_runtime_knowledge, mount_memory, mount_knowledge_sharing, direct_investigator_value))
        self.prompt, self.tools, self.skill_packages = (variant['prompt'], tuple(variant['tools']), variant['skills'])
        expected = {'prompt_hash': digest([self.prompt, self.skill_packages, frozen.prompt_hash_tag]), 'tools_hash': digest([self.tools, self.skill_packages]), 'schema_hash': frozen.schema_hash}
        if variant['profile'] != expected:
            raise prompt_source.SnapshotMismatch('Current Director identity differs from frozen content')
        self.profile = DirectorProfile(model=model.model, configuration_hash=model.configuration_hash, limits=self.limits, **variant['profile'])
        self.progress_skill = None
        self.scripts = ScriptRegistry(SCRIPT_SKILL_ROOT, self.skill_packages, (MEMORY_SCRIPT,))
        self.confirmation_prefixes = ConfirmationPrefixes() if reuse_confirmation_prefix else None
        self.ttl_seconds = max(300, math.ceil(model.timeout_seconds) + 60)
        if self.ttl_seconds > 3600:
            raise ValueError('Director timeout leaves no bounded lease margin')

    def _guard(self, work, execution, frame):
        job, turn = JobService._current(work, execution.claim)
        if job.kind != 'director':
            raise AccessDenied('Director work requires a Director job')
        session = work.sessions.lock(job.session_id)
        binding = work.session_bindings.get(job.session_id)
        if session.state_version != frame.binding.state_version or session.state_version != turn.command.expected_state_version or binding is None or (binding.bundle_hash != frame.binding.bundle_hash) or (binding.release_id != frame.binding.release_id) or ((binding.scenario_id, binding.scenario_version, binding.rules_version) != (session.scenario_id, session.scenario_version, session.rules_version)):
            raise VersionConflict('Director input binding changed')
        if (turn.session_id, turn.turn_id, turn.execution_id, turn.revision) != (frame.binding.session_id, frame.binding.turn_id, frame.binding.execution_id, frame.binding.turn_revision):
            raise DirectorConflict('Director execution binding changed')
        return turn

    def _start(self, execution, frame, exposure, retry_failed):
        with self.work_factory() as work:
            turn = self._guard(work, execution, frame)
            row = work.states.get(turn.session_id, 'director', work_id(turn.turn_id), for_update=True)
            if row:
                record = DirectorRun.model_validate(row.payload)
                if (record.session_id, record.turn_id, record.character_id, record.base_state_version, record.bundle_hash) != (turn.session_id, turn.turn_id, turn.character_id, frame.binding.state_version, frame.binding.bundle_hash):
                    raise DirectorConflict('stored Director work has another input or profile')
                if record.profile != self.profile:
                    raise DirectorConflict('stored work is not the current runtime profile; use a new turn from completed progress')
                if record.status == 'draft_ready' or record.status == 'exhausted' or (record.status == 'failed' and (not retry_failed)):
                    return record
                if record.status in ('running', 'calling') and record.execution_id == turn.execution_id:
                    raise DirectorBusy('another handler still owns this Director attempt')
                trace = record.trace
                if record.status in ('running', 'calling'):
                    trace = (*trace, DirectorTrace(kind='interrupted', digest=digest(record.active_call_id), code='previous_execution_lost'))
                record = changed(record, status='running', execution_id=turn.execution_id, attempt_id='attempt-' + uuid4().hex, active_call_id=None, draft=None, error_code=None, exposure=exposure.record(), trace=trace, staged_proposal=None)
            else:
                record = DirectorRun(session_id=turn.session_id, turn_id=turn.turn_id, character_id=turn.character_id, base_state_version=frame.binding.state_version, bundle_hash=frame.binding.bundle_hash, profile=self.profile, status='running', execution_id=turn.execution_id, attempt_id='attempt-' + uuid4().hex, exposure=exposure.record())
            work.states.put(turn.session_id, 'director', work_id(turn.turn_id), record.model_dump(mode='json'), expected_version=row.version if row else None)
            work.commit()
            return record

    def _update(self, execution, frame, attempt, transform, *, in_work=False):
        with self.work_factory() as work:
            turn = self._guard(work, execution, frame)
            row = work.states.get(turn.session_id, 'director', work_id(turn.turn_id), for_update=True)
            if row is None:
                raise DirectorConflict('Director work disappeared')
            record = DirectorRun.model_validate(row.payload)
            if record.attempt_id != attempt or record.execution_id != turn.execution_id:
                raise DirectorConflict('Director attempt no longer owns its work')
            result = transform(record, work) if in_work else transform(record)
            from .runtime_budget import increased
            if increased(record, result) and (not self.runtime_budget.allow_in(work, turn.session_id, turn.turn_id, candidate_key=work_id(turn.turn_id), candidate=result, create=True)):
                result = terminal(record, 'exhausted', 'turn_budget_or_deadline')
            work.states.put(turn.session_id, 'director', work_id(turn.turn_id), result.model_dump(mode='json'), expected_version=row.version)
            work.commit()
            return result

    def _reserve_model(self, execution, frame, attempt, messages, tools=None):
        count = len(encoded(messages)) + len(encoded(self.tools if tools is None else tools))

        def reserve(record):
            limits = record.profile.limits
            if used(record, 'reserved_calls') >= limits.max_model_calls or count > limits.max_input_chars or used(record, 'total_input_chars') + count > limits.max_total_input_chars:
                return terminal(record, 'exhausted', 'model_or_input_budget')
            if record.status != 'running':
                raise DirectorBusy('model reservation is still outstanding')
            call_id = 'call-' + uuid4().hex
            return changed(record, status='calling', active_call_id=call_id, reserved_calls=record.reserved_calls + 1, total_input_chars=record.total_input_chars + count, trace=(*record.trace, DirectorTrace(kind='model_reserved', digest=digest(messages), code=call_id)))
        return self._update(execution, frame, attempt, reserve)

    def _reply(self, execution, frame, attempt, call_id, reply, code='received'):

        def save(record):
            if record.active_call_id != call_id:
                raise DirectorConflict('model response belongs to another reservation')
            return changed(record, status='running', active_call_id=None, trace=(*record.trace, DirectorTrace(kind='model_reply', digest=digest(reply.model_dump(mode='json')) if reply else digest(code), code=code, input_tokens=reply.input_tokens if reply else None, output_tokens=reply.output_tokens if reply else None)))
        return self._update(execution, frame, attempt, save)

    def _repair(self, execution, frame, attempt, paths):
        paths = tuple(dict.fromkeys((True for p in paths)))[:12]

        def repair(record):
            if used(record, 'revisions') >= record.profile.limits.max_revisions:
                return terminal(changed(record, validation_paths=paths), 'exhausted', 'revision_budget')
            return changed(record, revisions=record.revisions + 1, validation_paths=paths, trace=(*record.trace, DirectorTrace(kind='validation', digest=digest(paths), code='candidate_requires_revision')))
        return self._update(execution, frame, attempt, repair)

    def _tool(self, execution, frame, attempt, call, exposure, *, scope=None, offered=None, proposal_last=True, skill_actions=None, loaded_skills=frozenset()):
        by_name = {tool['name']: tool for tool in (self.tools if offered is None else offered)}
        spec = by_name.get(call.name)

        def reserve(record):
            if used(record, 'tool_calls') >= record.profile.limits.max_tool_calls:
                return terminal(record, 'exhausted', 'tool_budget')
            return changed(record, tool_calls=record.tool_calls + 1, trace=(*record.trace, DirectorTrace(kind='tool_reserved', digest=digest(call.model_dump(mode='json')), code=call.name if call.name in by_name else 'tool_not_allowed')))
        record = self._update(execution, frame, attempt, reserve)
        if record.status == 'exhausted':
            return (record, None)
        if frame.event_reference_aliases:
            call = call.model_copy(update={'arguments': resolve_event_references(call.arguments, frame.event_reference_aliases)})
        value_evidence = None
        route_binding = None
        argument_path = ()
        public_validated = False
        if call.name in self.action_names:
            if scope is None:
                return self._action_tool(execution, frame, attempt, call, exposure)
        try:
            if scope is not None:
                if call.name not in by_name:
                    raise ActionRejected('tool_not_available_in_this_request')
                if not proposal_last:
                    raise ActionRejected('proposal_must_be_last')
                definition = scope.active[call.name]
                if call.name in ('run_skill_action', 'run_action'):
                    command = definition[0].model_validate(call.arguments)
                    definition = skill_actions.get(command.action) if skill_actions is not None else None
                    if definition is None:
                        if scope.all_skills and any((command.action in scope.extra.get(name, {}) for name in loaded_skills)):
                            raise ActionRejected('skill_action_unavailable_in_this_room')
                        raise ActionRejected('skill_action_unavailable_load_skill_first')
                    call = call.model_copy(update={'name': command.action, 'arguments': command.arguments})
                    spec = specs({call.name: definition})[0]
                    argument_path = ('arguments',)
                if call.name in {'check', 'combat_check', 'resource_check', 'hidden_check', 'propose_turn', *RESOURCE_ACTIONS}:
                    return self._action_tool(execution, frame, attempt, call, exposure, scope=scope, spec=spec, definition=definition, argument_path=argument_path)
                request = definition[0].model_validate(call.arguments)
                public_validated = True
                if call.name in ('load_skill', 'skill'):
                    data = scope.load(request)
                elif call.name == 'run_script':
                    entry = scope.scripts.entries.get(request.script)
                    if entry is not None and entry[0].skill in loaded_skills and (entry[0].skill in scope.operation_skills):
                        public_validated = False
                        spec = {'parameters': entry[0].arguments.model_json_schema()}
                        argument_path = ('arguments',)
                        entry[0].arguments.model_validate(request.arguments)
                        public_validated = True
                    data = scope.scripts.run(scope, execution.claim, request, loaded_skills)
                elif call.name == 'find_scene_route':
                    from .scene_routes import query_route
                    route_binding, data = query_route(self.contexts, execution.claim, frame.binding, request.scene_name)
                elif call.name == 'read_skill_reference':
                    if scope.dsh_skills and request.name.replace('-', '_') not in loaded_skills:
                        raise ActionRejected('skill_reference_not_available')
                    data = scope.skill_reference(request)
                elif call.name in ('prepare_state', 'prepare_progress') or call.name in ATOMIC_PREPARATIONS:
                    data = prepare(scope, call.name, request)
                else:
                    result = scope.read(execution.claim, call.name, request)
                    exposure.tool(result.kind, result, require_excerpt_text=True)
                    if call.name == 'read_investigator_value' and self.direct_investigator_value:
                        value_evidence = InvestigatorValueEvidence(character_id=record.character_id, field_kind=request.kind, key=request.key, text=result.data['text'])
                    data = scope.memory_source_view(result.data) if result.kind == 'memory_sources' else read_material(result, frame=frame, routing_hints=True)
                payload = {'status': 'ok', 'result': data}
            elif call.name == 'load_skill' and self.progress_skill is not None:
                request = LoadSkillQuery.model_validate(call.arguments)
                payload = {'status': 'ok', 'result': {'material_kind': 'director_skill_instructions', 'name': request.name, 'instructions': self.progress_skill}}
            else:
                result = invoke_model_read(self.contexts, execution.claim, frame.binding, call.name, call.arguments, scoped=True, protect=True)
                exposure.tool(call.name, result)
                view = semantic_query_view
                payload = {'status': 'ok', 'result': view(result)}
        except ContextBudgetExceeded:
            from .tool_contracts import budget_feedback
            payload = budget_feedback(call.name, room=frame.data.get('tool_contract_mode') == 'room_materials')
        except ValidationError as error:
            from .tool_contracts import argument_feedback, conversion_feedback
            payload = conversion_feedback() if public_validated else argument_feedback(error, spec, tool=call.name, prefix=argument_path)
        except ActionRejected as error:
            payload = {'status': 'rejected', 'code': error.code}
            if isinstance(error, SceneNameRejected):
                payload['instruction'] = error.instruction
            if error.code in ('skill_action_unavailable_in_this_room', 'skill_script_unavailable_in_this_room'):
                payload['instruction'] = '请按回包中本房间可用的资源继续主持。'
            elif scope is not None and scope.dsh_skills and (error.code in ('skill_action_unavailable_load_skill_first', 'skill_script_unavailable_load_skill_first', 'skill_reference_not_available')):
                payload['instruction'] = '先调用 skill 加载对应指引，再根据上一个回包的资源说明选择。'
            elif error.code == 'skill_action_unavailable_load_skill_first':
                payload['instruction'] = '先加载相应 Skill，再从它上一轮返回的 available_actions 中选择。'
            elif error.code == 'skill_script_unavailable_load_skill_first':
                payload['instruction'] = '先加载相应 Skill，再调用它上一轮返回的 available_scripts。'
        except ContextError as error:
            from .tool_contracts import read_feedback
            payload = read_feedback(error, tool=call.name)

        def retain_read(current):
            evidence = current.investigator_value_evidence
            if value_evidence is not None and payload['status'] == 'ok' and (value_evidence not in evidence):
                evidence = (*evidence, value_evidence)
            routes = current.scene_routes
            if route_binding is not None and payload['status'] == 'ok':
                routes = {**routes, data['route_ref']: route_binding}
            return changed(current, exposure=exposure.record(), investigator_value_evidence=evidence, scene_routes=routes, trace=(*current.trace, DirectorTrace(kind='tool_result', digest=digest(payload), code='read_ok' if payload['status'] == 'ok' else 'read_rejected')))
        record = self._update(execution, frame, attempt, retain_read)
        return (record, {'role': 'tool', 'tool_call_id': call.id, 'content': encoded(project_event_references(payload, frame.event_reference_aliases))})

    def _action_tool(self, execution, frame, attempt, call, exposure, *, scope=None, spec=None, definition=None, argument_path=()):
        payload = {}
        public_validated = False

        def apply(record, work):
            nonlocal payload, public_validated
            name, args = (call.name, call.arguments)
            if scope is not None:
                request = definition[0].model_validate(args)
                public_validated = True
                if name == 'propose_turn':
                    updated, result = propose(self.actions, work, frame, record, scope, request)
                elif name == 'hidden_check':
                    if not any((row['id'] == request.rule for row in frame.data.get('authorized_hidden_checks', ()))):
                        raise ActionRejected('hidden_check_rule_not_provided')
                    updated, result = self.actions.hidden_in(work, frame, record, request.rule)
                elif scope.confirm:
                    if name in RESOURCE_ACTIONS:
                        request = ResourceParameters.model_validate(request.resource_arguments())
                        name = 'resource_check'
                    _, args = check_request(record, name, request, guided=True)
                    explanation = None
                    explanation = RollExplanation(goal=request.goal, reason=getattr(request, 'reason', None), pushed_from=getattr(request, 'pushed_from', None), risk=getattr(request, 'risk', None), push=getattr(request, 'push', False))
                    updated, result = self.actions.guided_in(work, frame, record, args, explanation=explanation, required=getattr(request, 'required', False), enforce_required=True)
                else:
                    name, args = check_request(record, name, request)
                    guard_cancelled_plan(work, record, args)
                    updated, result = self.actions.invoke_in(work, frame, record, name, args)
                    if updated.status == 'waiting_input':
                        result = {'ref': args['action_key'], 'status': 'waiting_input'}
                    elif name == 'request_check_confirmation':
                        result = {'ref': args['action_key'], 'decision': result['decision']}
            else:
                updated, result = self.actions.invoke_in(work, frame, record, name, args)
            if 'calculation' in result:
                calculation = check_view(result['calculation'])
                result = calculation_result(calculation)
            payload = {'status': 'ok', 'result': result}
            return changed(updated, trace=(*updated.trace, DirectorTrace(kind='tool_result', digest=digest(payload), code='capability_ok')))
        try:
            record = self._update(execution, frame, attempt, apply, in_work=True)
            exposure.values = Exposure.from_record(record.exposure).values
        except (ValidationError, ActionRejected, CheckConflict, UnsupportedRule, SettlementConflict, MemoryConflict, GameplayError) as error:
            code = error.code if isinstance(error, (ActionRejected, ConstraintViolation)) else 'invalid_or_unavailable_capability'
            if isinstance(error, GameplayError):
                code = error.code
            elif isinstance(error, UnsupportedRule):
                code = 'unsupported_rule'
            payload = invalid_arguments(error, spec or next((s for s in self.tools if s['name'] == call.name), None)) if isinstance(error, ValidationError) else {'status': 'rejected', 'code': code, 'instruction': '本次操作已回滚。对照当前 schema、全部保存的计算及引用范围修正；已有计算时用普通结算，不可用无效果回复跳过。'}
            if isinstance(error, ValidationError):
                from .tool_contracts import argument_feedback, conversion_feedback
                payload = conversion_feedback() if public_validated else argument_feedback(error, spec, tool=call.name, prefix=argument_path)
            if scope is not None and (not isinstance(error, ValidationError)):
                facts_field = 'settlement' if scope.single_settlement else 'events'
                payload['instruction'] = f'本次操作未应用。证据只能用已经提供或读过的引用。已有检定时在 propose_turn 的 {facts_field} 中写明有依据的事实与检定结果。'
                if code == 'evidence_reference_not_read_or_ambiguous':
                    payload['instruction'] = '用摘录 ID、已发生记录 ID 或 check_id 作证据。原文文档 ID 与检定恢复 ref 不可引用。'
                    provided = exposure.record()
                    payload['available_evidence'] = {key: values[:8] for key, values in (('excerpts', provided.source_excerpt_ids), ('checks', provided.check_ids), ('history', provided.event_ids)) if values}
                elif code == 'reply_needs_source_events':
                    payload['instruction'] = '记录本轮实际发生的事实，或在 evidence 中补入支持结算的既有发生记录。' if scope.shared_settlement else '有多条拟发生事实时，在 reply_from 中列出正文依据的 e1、e2 等位置。'
                elif code == 'single_player_reply':
                    payload['instruction'] = '用 propose_turn 的 reply 提交一份完整正文。' if scope.shared_settlement else '用 propose_turn 的 reply 提交一份完整正文，并用 reply_from 关联依据。'
                elif code == 'shared_evidence_required':
                    payload['instruction'] = '将支持整份提案的原文或已发生记录 ID 放入 evidence。'
                elif code == 'choose_executed_check_for_rule_result':
                    payload['instruction'] = '用规则结果的 check_id 指定本轮真实执行的检定。'
                elif scope.stable and code in ('state_change_needs_occurrence', 'occurrence_reference_not_read'):
                    payload['instruction'] = '状态和正文引用已读的发生记录，或用 e1 等引用提案中在前的事实。剧本摘录可支持事实，但不能充当发生记录。'
                elif code == 'check_plan_cancelled_this_turn':
                    payload['instruction'] = '玩家已取消本轮的同一检定方案。保留检定结果未定，直接提交有独立依据的回应。'
                elif code == 'check_plan_already_bound_to_public_confirmation':
                    payload['instruction'] = '本轮同一方案已有公开确认，沿用原确认的实际决定。若已取消，不再改写行动或重新申请本轮同一检定；保留未掷骰和此前结果，提交承接取消的事实与正文。若仍待选择，等待原请求；不得改走暗骰。'
                else:
                    from .tool_contracts import capability_instruction
                    payload['instruction'] = capability_instruction(code)
            if isinstance(error, SceneNameRejected):
                payload['instruction'] = error.instruction
            if call.name == 'check' and isinstance(error, PercentileTargetUnavailable):
                payload.update(code='check_target_unavailable', field=error.field, instruction='该检定目标未配置有效数值。本次没有发起确认，也没有掷骰。')
                if error.suggested_key:
                    payload['suggested_key'] = error.suggested_key
                    payload['instruction'] += '若仍需这项检定，使用回包给出的准确标识重新发起玩家确认。'
            record = self._update(execution, frame, attempt, lambda r: changed(r, trace=(*r.trace, DirectorTrace(kind='tool_result', digest=digest(payload), code='capability_rejected'))))
        return (record, {'role': 'tool', 'tool_call_id': call.id, 'content': encoded(project_event_references(payload, frame.event_reference_aliases))})

    def run(self, execution, *, retry_failed=False):
        options = {'include_critical_events': True} if self.progress_skill is not None else {}
        options['include_investigator_conditions'] = True
        options['include_hidden_checks'] = True
        options['include_turn_summaries'] = True
        options['include_short_event_references'] = True
        options['include_inline_history_references'] = True
        options['include_scene_names'] = True
        options['include_scene_connections'] = True
        options['include_scene_routes'] = True
        options['visited_scene_routes_only'] = True
        options['include_tool_contract_guidance'] = True
        frame = self.contexts.build(execution.claim, **options)
        if frame.messages[0]['content'] != self.context_prompt:
            raise DirectorConflict('context prompt changed; create a new pinned Runner')
        visible = director_view(frame)
        visible = compact_view(visible)
        exposure = Exposure()
        exposure.initial(frame, visible=visible)
        record = self._start(execution, frame, exposure, retry_failed)
        if record.status != 'running':
            return record
        attempt = record.attempt_id
        pending = record.pending_roll_id
        prefix = None
        resolved = None
        if record.pending_roll_id is not None:
            if self.confirmation_prefixes is not None:
                prefix = self.confirmation_prefixes.take(record)

            def resolve(current, work):
                nonlocal resolved
                updated, resolved = self.actions.resume_guided_result_in(work, frame, current)
                return updated
            record = self._update(execution, frame, attempt, resolve, in_work=True)
            if record.status != 'running':
                return record
            frame = self.contexts.build(execution.claim, **options)
            visible = compact_view(director_view(frame))
            exposure = Exposure.from_record(record.exposure)
        scope = TurnTools(frame, self.contexts, self.progress_skill, material=True, confirm=True, workflow=True, packages=self.skill_packages, atomic=True, stable=True, scripts=self.scripts, dsh_skills=True, all_skills=True, separate_prompt=True, single_reply=True, single_settlement=True, shared_settlement=True, contracts_v2=True, finished_scene=True, history_references=True)
        if scope is not None:
            scope.active.update(EXPLAINED_CHECK_TOOL)
            scope.active.update(REQUIRED_CHECK_TOOL)
            scope.active.update(AGENT_CHECK_TOOL)
            scope.active.update(MARKDOWN_FINISHED_SCENE_TOOL)
            scope.active.update(ROUTED_SCENE_TOOLS)
            if not self.mount_runtime_knowledge:
                scope.active.pop('runtime_knowledge', None)
            if not self.mount_memory:
                scope.active.pop('run_script', None)
                scope.available.discard('memory')
                scope.operation_skills.discard('memory')
            if not self.mount_knowledge_sharing:
                scope.available.discard('knowledge_sharing')
                scope.operation_skills.discard('knowledge_sharing')
            if self.direct_investigator_value:
                scope.available.discard('investigator_value')
                scope.operation_skills.discard('investigator_value')
                scope.active.update(INVESTIGATOR_VALUE_TOOL)
            from .tool_contracts import CHECK, declarations
            scope.active = declarations(scope.active, room=frame.data.get('tool_contract_mode') == 'room_materials', history_references=True, scene=bool(frame.data.get('scene_mode')))
            scope.active['check'] = CHECK
        if visible is None:
            messages = [dict(m) for m in frame.messages]
            messages[0]['content'] += '\n' + self.prompt
            messages[1]['content'] = encoded(without_investigator_sheet(frame.data))
        else:
            packet = visible
            render = material_packet
            packet = render(frame, visible, bindings=record.action_bindings, separate_keeper_notes=True)
            packet.pop('active_character_knowledge', None)
            packet['recent_occurrences'] = brief_turn_history(frame, packet, inline_references=True)
            if 'room_material_directory' in frame.data:
                packet['room_material_directory'] = frame.data['room_material_directory']
            if record.investigator_value_evidence:
                packet['investigator_value_reads'] = [row.text for row in record.investigator_value_evidence]
            if frame.event_reference_aliases:
                packet = project_event_references(packet, frame.event_reference_aliases)
            if scope is not None:
                refs = packet.setdefault('references', {})
                checks = refs.pop('confirmed_check_arguments_by_action_key', {})
                if checks:
                    refs['confirmed_checks'] = list(checks)
                if not scope.dsh_skills:
                    refs['skills'] = scope.skill_index()
            if frame.data.get('authorized_hidden_checks'):
                packet['authorized_hidden_checks'] = [f"[{row['id']}] {row['purpose']}。触发条件：{row['trigger']}。玩家可知：{row['player_view']}。原文 {'、'.join(row['source_refs'])}" for row in frame.data['authorized_hidden_checks']]
            catalog = scope.skill_catalog() if scope is not None and scope.dsh_skills else None
            content = director_input(packet, catalog, semantic=True)
            messages = [{'role': 'system', 'content': self.prompt}, {'role': 'user', 'content': content}]
        if scope is None:
            messages[0]['content'] += '\nJSON Schema:\n' + encoded((DirectorConclusion if self.actions else DirectorDraft).model_json_schema())
        if record.validation_paths:
            messages.append({'role': 'user', 'content': encoded(director_validation_feedback(record, actions=bool(self.actions)) if scope is None else {'issues': record.validation_paths, 'instruction': '用 propose_turn 提交完整候选。'})})
        if self.actions and record.review_feedback:
            feedback = render_revision(record.review_feedback, names_from(frame), grouped=True, compact=True, shared=True, plain_labels=record.review_feedback.candidate_labels == 'plain', candidate_version=record.review_feedback.candidate_version)
            feedback = project_event_references(feedback, frame.event_reference_aliases)
            messages.append({'role': 'user', 'content': review_notice(feedback)})
        elif self.actions and record.review_feedback:
            feedback = revision_feedback(record)
            issue = feedback['review_feedback_not_history']
            feedback['review_feedback_not_history'] = fields(issue, 'summary', 'issues')
            if issue.get('proposal') is not None:
                feedback['review_feedback_not_history']['proposal'] = proposal_view(issue['proposal'])
            feedback['harness_proposal_lifecycle'].pop('superseded_proposal_hash')
            if scope is not None:
                feedback = {'review_feedback': feedback['review_feedback_not_history'], 'instruction': '按审阅问题修改事实和正文，再用 propose_turn 重新提交完整候选。'}
            messages.append({'role': 'user', 'content': encoded(feedback)})
        seen_tool_ids = set()
        budget_position = None
        fixed_offered = specs(scope.active) if scope is not None and scope.stable else None
        prefix_signature = confirmation_signature(scope, packet, fixed_offered, record) if self.confirmation_prefixes is not None else None
        if pending is not None:
            resumed = False
            result = calculation_result(check_view(resolved['calculation'])) if 'calculation' in resolved else resolved
            if prefix is not None and prefix.signature == prefix_signature:
                continuation = [*prefix.messages, {'role': 'tool', 'tool_call_id': prefix.call_id, 'content': encoded({'status': 'ok', 'result': result})}]
                count = len(encoded(continuation)) + len(encoded(fixed_offered))
                if count <= record.profile.limits.max_input_chars and used(record, 'total_input_chars') + count <= record.profile.limits.max_total_input_chars and prefix.restore_scope(scope):
                    for key, values in prefix.exposure.model_dump().items():
                        exposure.values[key].update(values)
                    messages, seen_tool_ids = (continuation, set(prefix.tool_ids))
                    resumed = True
            if not resumed:
                text = check_line(result) if 'check_id' in result else result.get('text')
                if text:
                    messages.append({'role': 'user', 'content': '## 本轮检定确认处理结果\n' + text})
            trace = DirectorTrace(kind='confirmation_resume', digest=digest(pending), code='prefix_reused' if resumed else 'packet_rebuilt')
            record = self._update(execution, frame, attempt, lambda r: changed(r, exposure=exposure.record(), trace=(*r.trace, trace)))
        while True:
            execution.heartbeat(ttl_seconds=self.ttl_seconds, checkpoint_refs={'director_work_id': work_id(record.turn_id)})
            offered = fixed_offered or (specs(scope.active) if scope is not None else self.tools)
            record = self._reserve_model(execution, frame, attempt, messages, offered)
            if record.status == 'exhausted':
                return record
            call_id = record.active_call_id
            try:
                reply = self.model.respond(messages, offered)
                reply = validated_reply(reply)
                if len(encoded(reply.model_dump(mode='json'))) > self.limits.max_output_chars:
                    raise DirectorProtocolError('model reply exceeds output budget')
            except DirectorModelUnavailable:
                return self._update(execution, frame, attempt, lambda r: terminal(r, 'failed', 'model_unavailable'))
            except DirectorModelError as error:
                code = error.code
                return self._update(execution, frame, attempt, lambda r: terminal(r, 'failed', code))
            except (DirectorProtocolError, ValidationError) as error:
                execution.heartbeat(ttl_seconds=self.ttl_seconds)
                code = error.trace_code if isinstance(error, DirectorProtocolError) else 'invalid_model_protocol'
                self._reply(execution, frame, attempt, call_id, None, code)
                record = self._repair(execution, frame, attempt, ('model_reply.invalid_protocol',))
                if record.status == 'exhausted':
                    return record
                messages.append({'role': 'user', 'content': encoded(director_validation_feedback(record, actions=bool(self.actions)) if scope is None else {'instruction': '按当前工具参数格式重新调用，完成时使用 propose_turn。'})})
                continue
            execution.heartbeat(ttl_seconds=self.ttl_seconds)
            record = self._reply(execution, frame, attempt, call_id, reply)
            messages.append(assistant_message(reply))
            if reply.tool_calls:
                ids = [call.id for call in reply.tool_calls]
                if len(ids) != len(set(ids)) or seen_tool_ids.intersection(ids):
                    return self._update(execution, frame, attempt, lambda r: terminal(r, 'failed', 'duplicate_tool_call_id'))
                seen_tool_ids.update(ids)
                skill_actions = scope.skill_actions.copy() if scope is not None and scope.stable else None
                loaded_skills = frozenset(scope.loaded) if self.scripts is not None else frozenset()
                for call in reply.tool_calls:
                    execution.heartbeat(ttl_seconds=self.ttl_seconds)
                    proposal_last = call.name != 'propose_turn' or call is reply.tool_calls[-1]
                    record, result = self._tool(execution, frame, attempt, call, exposure, scope=scope, offered=offered, proposal_last=proposal_last, skill_actions=skill_actions, loaded_skills=loaded_skills)
                    if prefix_signature is not None and record.status == 'waiting_input' and (call.name == 'check') and (call is reply.tool_calls[-1]) and (not scope.prepared) and (len(encoded(messages)) <= self.limits.max_input_chars):
                        self.confirmation_prefixes.save(record, ConfirmationPrefix.capture(prefix_signature, messages, call.id, seen_tool_ids, scope, record))
                    if record.status in ('exhausted', 'waiting_input', 'draft_ready'):
                        return record
                    messages.append(result)
                continue
            if scope is not None:
                messages[-1]['content'] = ''
                record = self._repair(execution, frame, attempt, ('propose_turn_required',))
                if record.status == 'exhausted':
                    return record
                messages.append({'role': 'user', 'content': '请调用 propose_turn 提交可审阅的本轮候选。'})
                continue
            try:
                value = json.loads(reply.content)
                if self.actions:
                    draft, paths = self.actions.conclusion(record, value)
                else:
                    draft, paths = (DirectorDraft.model_validate(value), ())
                if draft is not None:
                    paths = (*paths, *exposure.validate(draft, frame))
                    if self.actions:
                        paths = (*paths, *self.actions.final_paths(record, draft, frame))
            except (ValueError, RecursionError) as error:
                paths = tuple(('.'.join((str(x) for x in e['loc'])) for e in error.errors())) if isinstance(error, ValidationError) else ('final_json_object_required',)
                draft = None
            if paths:
                messages[-1]['content'] = ''
                record = self._repair(execution, frame, attempt, paths)
                if record.status == 'exhausted':
                    return record
                messages.append({'role': 'user', 'content': encoded(director_validation_feedback(record, actions=bool(self.actions)))})
                continue
            return self._update(execution, frame, attempt, lambda r: terminal(changed(r, exposure=exposure.record(), validation_paths=()), 'draft_ready', None, draft=draft))
