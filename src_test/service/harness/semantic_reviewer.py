"""Persisted read-only semantic review, fenced by the active Director execution."""
import json
from src_test.domain.game.runtime_budget import used
import math
from uuid import uuid4
from pydantic import ValidationError
from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable, DirectorProtocolError
from src_test.domain.game.review import ReviewBusy, ReviewConflict, ReviewEvaluation, ReviewLimits, ReviewProfile, ReviewTrace, ReviewUnavailable, ReviewWork, VERIFIED_RULE_PROFILE
from src_test.domain.game.settlement import SettlementReviewDecision
from src_test.domain.scenario.preparation import digest
from src_test.service.job_service import JobService
from . import prompt_source, versions
from .context_manager import ContextManager
from .director_runner import encoded
from .review_context import proposal_source_refs
from .model_messages import validated_reply
from .review_items import ReviewItemsError, decode_review_note
from .review_packet import evidence_packet, proposal_evidence

def review_work_id(turn_id):
    return 'semantic-review-' + digest(turn_id)

def change(record, **values):
    return ReviewWork.model_validate({**record.model_dump(), **values})

def stop(record, status, code):
    return change(record, status=status, error_code=code, attempt_id=None, active_call_id=None)

def candidate_number(record, proposal):
    """A new submitted proposal advances the label; transport/format retries do not."""
    hashes = tuple(dict.fromkeys((result.proposal_hash for result in record.results)))
    return hashes.index(proposal.content_hash) + 1 if proposal.content_hash in hashes else len(hashes) + 1

class SemanticReviewer:

    def __init__(self, work_factory, model, *, limits=None, contexts=None, runtime_budget=None, semantic_view=True, semantic_version=versions.CURRENT_REVIEW_VERSION, snapshot_version=None):
        versions.require_current_version(versions.CURRENT_DIRECTOR_VERSION if snapshot_version is None else snapshot_version)
        if not semantic_view or semantic_version != versions.CURRENT_REVIEW_VERSION:
            raise ValueError('Only the current scene reviewer is supported')
        from .runtime_budget import RuntimeBudget
        self.work_factory, self.model = (work_factory, model)
        self.limits = limits or ReviewLimits()
        self.contexts = contexts or ContextManager(work_factory)
        allowed = {tool['name'] for tool in ContextManager.tool_specs()}
        if any((tool['name'] not in allowed for tool in self.contexts.tool_specs())):
            raise ValueError('semantic review requires the base read-only tool scope')
        self.runtime_budget = runtime_budget or RuntimeBudget()
        self.semantic_view, self.semantic_version = (True, versions.CURRENT_REVIEW_VERSION)
        self.snapshot_version = versions.CURRENT_DIRECTOR_VERSION
        self.protect_actor_data, self.contract_guidance = (True, False)
        frozen = prompt_source.snapshot().review
        self.prompt, self.tools, self.schema = (frozen.prompt, frozen.tools, frozen.schema)
        self.fact_summary_prompt = frozen.fact_summary
        self.profile = ReviewProfile(model=model.model, configuration_hash=model.configuration_hash, prompt_hash=frozen.identity['prompt_hash'], tools_hash=frozen.identity['tools_hash'], schema_hash=frozen.schema_hash, rule_profile_hash=digest(VERIFIED_RULE_PROFILE), limits=self.limits)
        self.ttl_seconds = max(300, math.ceil(model.timeout_seconds) + 60)
        if self.ttl_seconds > 3600:
            raise ValueError('review timeout leaves no bounded lease margin')

    def bind(self, execution, *, retry_failed=False):
        return BoundReviewer(self, execution, retry_failed=retry_failed)

    def accepts_profile(self, profile):
        return profile == self.profile

    def candidate_label_mode(self, profile):
        return 'numbered' if profile == self.profile else None

    def _guard(self, work, execution, context, proposal):
        job, turn = JobService._current(work, execution.claim)
        session = work.sessions.lock(job.session_id)
        binding = work.session_bindings.get(job.session_id)
        if job.kind != 'director' or turn != context.turn or turn.session_id != context.session_id or (binding is None) or ((binding.release_id, binding.bundle_hash) != (context.release_id, context.bundle_hash)) or (session.state_version != context.progress.state_version) or (session.state_version != proposal.expected_state_version) or (context.proposal_hash != proposal.content_hash) or (work.checks.for_turn(turn.session_id, turn.turn_id) != context.checks):
            raise ReviewConflict('review inputs or execution changed')
        return turn

    def _start(self, execution, context, proposal, retry_failed):
        with self.work_factory() as work:
            turn = self._guard(work, execution, context, proposal)
            row = work.states.get(turn.session_id, 'director', review_work_id(turn.turn_id), for_update=True)
            if row:
                record = ReviewWork.model_validate(row.payload)
                if (record.session_id, record.turn_id, record.base_state_version, record.bundle_hash) != (turn.session_id, turn.turn_id, proposal.expected_state_version, context.bundle_hash):
                    raise ReviewConflict('stored review has another profile or binding')
                if record.profile != self.profile:
                    raise ReviewConflict('stored work is not the current runtime profile; use a new turn from completed progress')
                cached = next((r for r in record.results if r.request_hash == context.request_hash), None)
                if cached:
                    return (record, cached)
                if record.status == 'exhausted' or (record.status == 'failed' and (not retry_failed)):
                    raise ReviewUnavailable(True)
                if record.status in ('running', 'calling') and record.execution_id == turn.execution_id:
                    raise ReviewBusy('another handler owns this review')
                if used(record, 'request_count') >= self.limits.max_requests:
                    record = stop(record, 'exhausted', 'review_request_budget')
                else:
                    trace = record.trace
                    if record.status in ('running', 'calling'):
                        trace = (*trace, ReviewTrace(kind='interrupted', digest=digest(record.active_call_id), code='previous_execution_lost'))
                    record = change(record, status='running', execution_id=turn.execution_id, attempt_id='review-attempt-' + uuid4().hex, active_call_id=None, request_hash=context.request_hash, request_count=record.request_count + 1, format_revisions=0, error_code=None, trace=trace)
            else:
                record = ReviewWork(session_id=turn.session_id, turn_id=turn.turn_id, base_state_version=proposal.expected_state_version, bundle_hash=context.bundle_hash, profile=self.profile, status='running', execution_id=turn.execution_id, attempt_id='review-attempt-' + uuid4().hex, request_hash=context.request_hash, request_count=1)
            work.states.put(turn.session_id, 'director', review_work_id(turn.turn_id), record.model_dump(mode='json'), expected_version=row.version if row else None)
            work.commit()
            if record.status == 'exhausted':
                raise ReviewUnavailable(record.error_code)
            return (record, None)

    def _update(self, execution, context, proposal, attempt, transform):
        with self.work_factory() as work:
            turn = self._guard(work, execution, context, proposal)
            row = work.states.get(turn.session_id, 'director', review_work_id(turn.turn_id), for_update=True)
            if row is None:
                raise ReviewConflict('review work missing')
            record = ReviewWork.model_validate(row.payload)
            if record.execution_id != turn.execution_id or record.attempt_id != attempt or record.request_hash != context.request_hash:
                raise ReviewConflict('review attempt no longer owns its result')
            result = transform(record)
            from .runtime_budget import increased
            denied = increased(record, result) and (not self.runtime_budget.allow_in(work, turn.session_id, turn.turn_id, candidate_key=review_work_id(turn.turn_id), candidate=result, create=True))
            if denied:
                result = stop(record, 'exhausted', 'turn_budget_or_deadline')
            work.states.put(turn.session_id, 'director', row.entity_id, result.model_dump(mode='json'), expected_version=row.version)
            work.commit()
            if denied:
                raise ReviewUnavailable('turn_budget_or_deadline')
            return result

    def _reserve(self, execution, context, proposal, attempt, messages, tools):
        count = len(encoded(messages)) + len(encoded(tools))

        def reserve(r):
            if used(r, 'reserved_calls') >= self.limits.max_model_calls or count > self.limits.max_input_chars or used(r, 'total_input_chars') + count > self.limits.max_total_input_chars:
                return stop(r, 'exhausted', 'review_model_or_input_budget')
            if r.status != 'running':
                raise ReviewBusy('review call still outstanding')
            call_id = 'review-call-' + uuid4().hex
            return change(r, status='calling', active_call_id=call_id, reserved_calls=r.reserved_calls + 1, total_input_chars=r.total_input_chars + count, trace=(*r.trace, ReviewTrace(kind='model_reserved', digest=digest(messages), code=call_id)))
        return self._update(execution, context, proposal, attempt, reserve)

    def _repair(self, execution, context, proposal, attempt, paths):

        def repair(r):
            if r.format_revisions >= self.limits.max_format_revisions:
                return stop(r, 'exhausted', 'review_format_budget')
            return change(r, format_revisions=r.format_revisions + 1, trace=(*r.trace, ReviewTrace(kind='validation', digest=digest(paths), code='review_output_requires_revision')))
        return self._update(execution, context, proposal, attempt, repair)

    @staticmethod
    def _paths(result, exposure, proposal, *, allow_context_only=False, require_approval_evidence=True):
        paths = []
        evidence = [*result.evidence, *(e for i in result.issues for e in i.evidence)]
        for ref in evidence:
            key = {'source_excerpt': 'source_excerpt_ids', 'game_event': 'event_ids', 'check_result': 'check_ids'}[ref.kind]
            if ref.id not in exposure.values[key]:
                paths.append('review.evidence.not_provided')
        for issue in result.issues:
            node = proposal.model_dump(mode='json')
            for part in issue.target_path:
                if isinstance(node, dict) and part in node:
                    node = node[part]
                elif isinstance(node, list) and part.isdigit() and (int(part) < len(node)):
                    node = node[int(part)]
                else:
                    paths.append('review.issue.target_path_unavailable')
                    break
        context_only = allow_context_only and (not proposal.steps) and (not proposal.check_ids) and all((row.context_basis == 'current_turn' for row in proposal.disclosures))
        if require_approval_evidence and result.verdict == 'approve' and (proposal.steps or proposal.disclosures or proposal.check_ids) and (not result.evidence) and (not context_only):
            paths.append('review.approval.requires_grounding')
        return tuple(dict.fromkeys(paths))

    def _cited_checks(self, execution, context, proposal):
        current = {row.check_id for row in context.checks}
        refs = {ref.id for ref in proposal_evidence(proposal) if ref.kind == 'check_result'} - current
        if not refs:
            return ()
        with self.work_factory() as work:
            turn = self._guard(work, execution, context, proposal)
            rows = tuple((work.checks.get(turn.session_id, ref) for ref in sorted(refs)))
            if any((row is None or row.applied_state_version is None for row in rows)):
                raise ReviewConflict('cited prior check is not settled room evidence')
            return rows

    def review(self, execution, context, proposal, *, retry_failed=False, branch=None):
        if branch and branch.proposal_hash != proposal.content_hash:
            raise ReviewConflict("director branch does not match candidate")
        from .semantic_view import director_view
        options = {'include_investigator_conditions': True}
        options['include_critical_events'] = True
        options['include_turn_summaries'] = True
        options['include_scene_connections'] = True
        source_refs = proposal_source_refs(context, proposal)
        frame = self.contexts.build(execution.claim, preferred_source_refs=source_refs, include_current_event_sources=True, **options)
        record, cached = self._start(execution, context, proposal, retry_failed)
        if cached:
            return cached
        attempt = record.attempt_id
        visible = director_view(frame, review=True)
        checks = self._cited_checks(execution, context, proposal)
        messages, exposure, aliases, _, _ = evidence_packet(
            frame, visible, context, proposal, checks, self.prompt, schema=None, grouped=True, compact=True,
            shared=True, version=candidate_number(record, proposal), semantic_push=True, scene_consistency=True,
            plain_labels=True, fact_summary_prompt=self.fact_summary_prompt, versioned_labels=True, branch=branch)
        # Match provider declarations for prefix reuse. The reviewer has no dispatcher.
        tools = branch.tools if branch else self.tools
        budget_position = None
        while True:
            execution.heartbeat(ttl_seconds=self.ttl_seconds, checkpoint_refs={'semantic_review_work_id': review_work_id(record.turn_id)})
            record = self._reserve(execution, context, proposal, attempt, messages, tools)
            if record.status == 'exhausted':
                raise ReviewUnavailable(record.error_code)
            call_id = record.active_call_id
            reply = None
            invalid = False
            protocol_code = 'invalid_protocol'
            try:
                reply = self.model.respond(messages, tools)
                reply = validated_reply(reply)
                if len(encoded(reply.model_dump(mode='json'))) > self.limits.max_output_chars:
                    raise DirectorProtocolError('review response too large')
            except (DirectorModelError, DirectorModelUnavailable) as error:
                code = error.code if isinstance(error, DirectorModelError) else 'review_model_unavailable'
                self._update(execution, context, proposal, attempt, lambda r: stop(r, 'failed', code))
                raise ReviewUnavailable(code) from None
            except (DirectorProtocolError, ValidationError) as error:
                invalid = True
                if isinstance(error, DirectorProtocolError) and error.diagnostics:
                    protocol_code = error.trace_code
            execution.heartbeat(ttl_seconds=self.ttl_seconds)

            def save_reply(r):
                if r.active_call_id != call_id:
                    raise ReviewConflict('review reply has another call binding')
                return change(r, status='running', active_call_id=None, trace=(*r.trace, ReviewTrace(kind='model_reply', digest=digest(reply.model_dump(mode='json')) if reply and (not invalid) else digest(protocol_code), code='received' if not invalid else protocol_code, input_tokens=reply.input_tokens if reply else None, output_tokens=reply.output_tokens if reply else None)))
            record = self._update(execution, context, proposal, attempt, save_reply)
            paths = ('review.invalid_protocol',) if invalid else ()
            if not invalid and reply.tool_calls:
                paths = ('review.tool_not_mounted',)
            if not paths:
                try:
                    value = json.loads(reply.content)
                    result = decode_review_note(value, proposal, exposure, aliases, approval_summary_only=True)
                    paths = self._paths(result, exposure, proposal, allow_context_only=True, require_approval_evidence=False)
                except ReviewItemsError as error:
                    paths = (str(error),)
                except (ValueError, RecursionError):
                    paths = ('review.json_or_schema_invalid',)
            if paths:
                record = self._repair(execution, context, proposal, attempt, paths)
                if record.status == 'exhausted':
                    raise ReviewUnavailable(record.error_code)
                feedback = {"review_validation_paths": paths, "instruction":
                            "请按“审阅结果”只返回一个 JSON 对象，不调用工具。approve 填 verdict 和 summary，revise、reject、uncertain 填 verdict 和 feedback。"}
                messages.append({'role': 'user', 'content': encoded(feedback)})
                continue
            decision = SettlementReviewDecision(review_id='review-' + digest([context.request_hash, self.profile.content_hash]), request_hash=context.request_hash, verdict='approve' if result.verdict == 'approve' else 'reject' if result.verdict == 'reject' else 'revise', reason=result.summary)
            evaluation = ReviewEvaluation(request_hash=context.request_hash, proposal_hash=proposal.content_hash, result=result, decision=decision)
            def complete(r):
                return stop(change(r, results=(*r.results, evaluation), continuation=None), 'decided', None)
            self._update(execution, context, proposal, attempt, complete)
            return evaluation

class BoundReviewer:
    """The adapter binds approval hashes; the model never supplies authority fields."""

    def __init__(self, service, execution, *, retry_failed=False):
        self.service, self.execution, self.retry_failed = (service, execution, retry_failed)
        self.branch = None
        self.last_evaluation = None

    def review(self, context, proposal):
        self.last_evaluation = self.service.review(self.execution, context, proposal, retry_failed=self.retry_failed, branch=self.branch)
        return self.last_evaluation.decision
