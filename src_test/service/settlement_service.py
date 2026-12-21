"""Two short transactions around external review, then one atomic settlement."""

from src_test.domain.game.access import AccessDenied
from . import value_service
from src_test.domain.game.memory import KnowledgeGrant
from src_test.domain.game.room_state import CharacterRuntime, NPCState, WorldState
from src_test.domain.game.settlement import (
    ConstraintViolation, GrantKnowledge, ModifyValue, MoveCharacter, NarrationInput, RecordOccurrence,
    ReviewRejected, ReviewRequired, ReviseProgress, SettlementConflict, SettlementProposal,
    SettlementReceipt, SettlementReviewContext, SettlementReviewDecision, TransferItem, UpdateNPC, UpdateWorld,
    receipt_from_record, receipt_id,
)
from src_test.domain.game.storage import GameEventRecord, VersionConflict
from src_test.domain.game.capabilities import GAMEPLAY_STEPS, GameplayError, TransferCash, TransferQuantity, SetCondition
from src_test.domain.game.checks import CheckConflict
from src_test.domain.game.rewards import CashFee
from src_test.domain.game.room_state import StateNotFound, StateInvariantError
from .gameplay_service import apply_gameplay, StatePreview, NullMemory
from .check_service import CheckService, apply_effect
from .job_service import JobService
from .memory_service import MemoryReader, MemoryService
from .room_state_service import RoomStateService
from .reward_service import project_payment, project_sheet
from .session_service import SessionService
from .turn_service import TurnService
from .runtime_history import read_history, read_states, rebuild_history


class SettlementService:
    def __init__(self, work_factory, *, reviewer=None, condition_agent=None):
        self.work_factory, self.reviewer = work_factory, reviewer
        self.condition_agent = condition_agent
        self.turns, self.checks = TurnService(work_factory), CheckService(work_factory)

    _history = staticmethod(read_history)
    _states = staticmethod(read_states)

    def _prepare(self, work, actor, session_id, turn_id, execution_id, expected_revision, proposal):
        turn = self.turns._owned(work, actor, session_id, turn_id)
        session = work.sessions.lock(session_id)
        saved = receipt_from_record(work.events.get(session_id, receipt_id(session_id, turn_id)))
        if saved is not None:
            binding = work.session_bindings.get(session_id)
            if (saved.proposal_hash != proposal.content_hash or saved.user_id != actor.user_id
                    or saved.character_id != turn.character_id or turn.status != "completed"
                    or turn.result_state_version != saved.state_version or binding is None
                    or (binding.release_id, binding.bundle_hash) != (saved.release_id, saved.bundle_hash)):
                raise SettlementConflict("completed turn is bound to different approved content")
            return saved, None, None
        guard = self.turns.for_settlement(work, session_id, turn_id,
            execution_id=execution_id, expected_revision=expected_revision)
        if proposal.expected_state_version != session.state_version:
            raise VersionConflict("proposal and room versions differ")
        reader = MemoryReader(work, session, turn_id=turn_id)
        checks = work.checks.for_turn(session_id, turn_id)
        if proposal.check_ids != tuple(c.check_id for c in checks):
            raise SettlementConflict("proposal must bind every saved calculation in order")
        context = SettlementReviewContext(session_id=session_id, release_id=reader.release.release_id,
            bundle_hash=reader.release.bundle_hash, proposal_hash=proposal.content_hash, turn=guard.record,
            scenario=reader.release.bundle, progress=reader.snapshot(), history=self._history(work, session_id),
            checks=checks, states=self._states(work, session_id), scene_copy=reader.scene_copy)
        self._validate(reader, context, proposal)
        return None, context, guard

    @staticmethod
    def _validate(reader, context, proposal):
        if proposal.scene_path:
            from .scenario_copy_service import ScenarioCopyService
            path = proposal.scene_path
            if context.scene_copy is None:
                raise ConstraintViolation("scene_route_requires_scene_mode")
            current = next(r for r in context.states if r.namespace == "character" and r.entity_id == context.turn.character_id)
            origin = current.payload["current"]["location_id"]
            moves = [(s.from_location_id, s.to_location_id) for s in proposal.steps
                     if s.kind == "move_character" and s.character_id == context.turn.character_id]
            scenes = context.scene_copy.decomposition.scenes
            edges = {(e.origin, e.destination) for e in context.scene_copy.decomposition.connections}
            visited = ScenarioCopyService.visited_from_records(context.scene_copy, context.states, context.history)
            if (path[0] != origin or not set(path) <= scenes.keys() or moves != list(zip(path, path[1:]))
                    or not set(moves) <= edges or not set(path[1:-1]) <= visited):
                raise ConstraintViolation("scene_route_invalid_or_unvisited_intermediate")
        if any(row.character_id != context.turn.character_id for row in proposal.investigator_value_evidence):
            raise ConstraintViolation("investigator_read_audience_mismatch")
        ledger, resolve = rebuild_history(reader, context.history, state_version=context.progress.state_version)
        ledger.evidence(proposal.shared_evidence, resolve)
        reserved_id = receipt_id(context.session_id, context.turn.turn_id)
        ledger.used_event_ids.add(reserved_id)
        known = {}
        for row in context.states:
            if row.namespace == "knowledge":
                grant = KnowledgeGrant.model_validate(row.payload)
                if grant.session_id != context.session_id or grant.value.knowledge_id != row.entity_id:
                    raise ConstraintViolation("knowledge_identity_disagrees")
                source = ledger.occurrences.get(grant.value.source_event_id)
                if source is None or source.category != grant.category:
                    raise ConstraintViolation("knowledge_source_disagrees")
                known[row.entity_id] = grant.value
        characters = {r.entity_id for r in context.states if r.namespace == "character"}
        enabled=any(r.namespace=='gameplay' and r.entity_id=='current' for r in context.states)
        has_values = any(isinstance(step, ModifyValue) for step in proposal.steps)
        preview=StatePreview(context.states) if enabled or has_values else None
        rule_evidence = {
            ref.id for step in proposal.steps
            if isinstance(step, RecordOccurrence) and step.value.category == "rule_result"
            for ref in step.value.evidence if ref.kind == "check_result"
        }
        if any(check.outcome.encounter is not None and check.check_id not in rule_evidence
               for check in context.checks):
            raise ConstraintViolation("encounter_requires_rule_result")
        has_rewards = any(check.outcome.reward is not None for check in context.checks)
        if has_rewards:
            SettlementService._preview_rewards(preview, context, proposal, rule_evidence)
        for step in proposal.steps:
            if isinstance(step, RecordOccurrence):
                ledger.evidence(step.value.evidence, resolve)
                ledger.occurrence(step.value)
            elif isinstance(step, ReviseProgress):
                ledger.evidence(step.value.evidence, resolve)
                ledger.revision(step.value, previous_phase_id=ledger.phase_id)
            elif isinstance(step, GrantKnowledge):
                value = step.value
                if value.knowledge_id in known or value.source_event_id not in ledger.occurrences:
                    raise ConstraintViolation("duplicate_knowledge_or_missing_source", value.knowledge_id)
                if not set(value.character_ids) <= characters:
                    raise ConstraintViolation("unknown_knowledge_audience")
                for previous in known.values():
                    if (previous.source_event_id, previous.disclosed_text) == (value.source_event_id, value.disclosed_text) and set(previous.character_ids) & set(value.character_ids):
                        raise ConstraintViolation("knowledge_already_granted")
                known[value.knowledge_id] = value
            else:
                ledger.evidence(step.evidence, resolve)
                if not any(r.kind == "game_event" for r in step.evidence):
                    raise ConstraintViolation("state_change_needs_occurrence")
                if isinstance(step, MoveCharacter) and step.character_id != context.turn.character_id:
                    raise AccessDenied("cannot move another player's character")
                if isinstance(step, TransferItem) and step.expected_holder.kind == "character" and step.expected_holder.id != context.turn.character_id:
                    raise AccessDenied("cannot transfer another player's inventory")
                if isinstance(step,GAMEPLAY_STEPS) and not enabled:
                    raise ConstraintViolation('gameplay_not_enabled')
                if isinstance(step,TransferQuantity) and step.expected_holder.kind=='character' and step.expected_holder.id!=context.turn.character_id:
                    raise AccessDenied("cannot transfer another player's inventory")
                if isinstance(step,SetCondition) and step.subject.kind=='character' and step.subject.id!=context.turn.character_id:
                    raise AccessDenied("cannot change another player's conditions")
                if isinstance(step,ModifyValue):
                    try:
                        value_service.authorize(preview, context.turn.character_id, step.target_kind, step.target_id)
                        value_service.apply(preview, step, context.checks)
                    except (StateNotFound,StateInvariantError):
                        raise ConstraintViolation("value_record_changed") from None
                    continue
                if enabled:
                    if isinstance(step,UpdateWorld) and step.elapsed_minutes:
                        raise ConstraintViolation('use_explicit_advance_time')
                    if isinstance(step,UpdateNPC):
                        try:npc=preview.npc(step.npc_id)
                        except StateNotFound:raise ConstraintViolation('unknown_npc') from None
                        if step.conditions!=npc.value.conditions:
                            raise ConstraintViolation('use_explicit_set_condition')
                    if isinstance(step,TransferCash):
                        account=next((a for a in preview.gameplay().value.accounts if a.id==step.from_account),None)
                        if account and account.holder.kind=='character' and account.holder.id!=context.turn.character_id:
                            raise AccessDenied("cannot spend another player's cash")
            if preview is not None:
                try:SettlementService._apply_step(preview,NullMemory(),step)
                except GameplayError as error:raise ConstraintViolation(error.code) from None
                except (StateNotFound,StateInvariantError):raise ConstraintViolation('invalid_gameplay_state') from None
        if has_rewards:
            actor = preview.character(context.turn.character_id).value.current
            unavailable = preview.gameplay().value.rewards.unavailable_conditions
            if actor.sheet.vitals.hit_points <= 0 or set(actor.conditions).intersection(unavailable):
                raise ConstraintViolation("reward_recipient_unavailable_after_proposal")
        for disclosure in proposal.disclosures:
            if disclosure.context_basis == "current_turn":
                if (proposal.steps or proposal.check_ids
                        or tuple(disclosure.character_ids) != (context.turn.character_id,)):
                    raise ConstraintViolation("context_reply_requires_no_effects_and_current_actor")
                continue
            if not set(disclosure.character_ids) <= characters or not set(disclosure.source_event_ids) <= set(ledger.occurrences):
                raise ConstraintViolation("invalid_disclosure_audience_or_source")

    @staticmethod
    def _preview_rewards(preview, context, proposal, rule_evidence):
        if preview is None:
            raise ConstraintViolation("reward_rules_not_enabled")
        definitions = {step.value.definition_id for step in proposal.steps if isinstance(step, RecordOccurrence)}
        character = preview.character(context.turn.character_id)
        current = character.value.current
        gameplay = preview.gameplay()
        policies = {p.id: p for p in gameplay.value.rewards.policies} if gameplay.value.rewards else {}
        sheet, state = current.sheet, gameplay.value
        try:
            for check in context.checks:
                if check.outcome.effect is not None:
                    sheet = sheet.model_copy(update={"vitals": apply_effect(sheet.vitals, check.outcome.effect)})
                reward = check.outcome.reward
                if reward is None:
                    continue
                policy = policies.get(reward.policy_id)
                if policy is None or check.check_id not in rule_evidence:
                    raise ConstraintViolation("reward_requires_rule_result")
                effect = policy.effect
                if (definitions.intersection(policy.disqualifying_events)
                        or (isinstance(effect, CashFee) and effect.deduction is not None
                            and effect.deduction.event_id in definitions)):
                    raise ConstraintViolation("reward_inputs_changed_in_proposal")
                sheet = project_sheet(sheet, reward)
                state = project_payment(state, reward.payment)
        except CheckConflict:
            raise ConstraintViolation("reward_snapshot_changed") from None
        preview.update_character(context.turn.character_id, current.model_copy(update={"sheet": sheet}),
                                 expected_version=character.version)
        preview.put_gameplay(state, expected_version=gameplay.version)

    @staticmethod
    def _apply_step(editor, memory, step):
        if isinstance(step,ModifyValue):
            value_service.apply(editor,step)
        elif isinstance(step,GAMEPLAY_STEPS):
            apply_gameplay(editor,step)
        elif isinstance(step, RecordOccurrence):
            memory.record_occurrence(step.value)
        elif isinstance(step, ReviseProgress):
            memory.revise_progress(step.value)
        elif isinstance(step, GrantKnowledge):
            memory.grant_knowledge(step.value)
        elif isinstance(step, MoveCharacter):
            current = editor.character(step.character_id)
            if current.value.current.location_id != step.from_location_id:
                raise SettlementConflict("character is no longer at the expected location")
            value = CharacterRuntime.model_validate({**current.value.current.model_dump(), "location_id": step.to_location_id})
            editor.update_character(step.character_id, value, expected_version=current.version)
        elif isinstance(step, TransferItem):
            current = editor.item(step.item_id)
            editor.transfer_item(step.item_id, step.expected_holder, step.destination, expected_version=current.version)
        elif isinstance(step, UpdateWorld):
            current = editor.world()
            value = WorldState(location_ids=tuple(dict.fromkeys((*current.value.location_ids, *step.add_location_ids))),
                elapsed_minutes=current.value.elapsed_minutes + step.elapsed_minutes,
                variables={**current.value.variables, **step.variables})
            editor.put_world(value, expected_version=current.version)
        elif isinstance(step, UpdateNPC):
            current = editor.npc(step.npc_id)
            value = NPCState.model_validate({**current.value.model_dump(), "location_id": step.location_id,
                "conditions": step.conditions, "variables": {**current.value.variables, **step.variables}})
            editor.put_npc(step.npc_id, value, expected_version=current.version)

    def settle(self, actor, session_id, turn_id, *, execution_id, expected_revision, proposal):
        from .harness.runtime_budget import RuntimeBudget
        proposal = SettlementProposal.model_validate(proposal.model_dump(mode="json"))
        with self.work_factory() as work:
            saved, context, _ = self._prepare(work, actor, session_id, turn_id, execution_id, expected_revision, proposal)
            if saved is not None:
                return saved
            RuntimeBudget.require_saved_in(work, session_id, turn_id)
        if self.reviewer is None:
            raise ReviewRequired("settlement requires an independent server review adapter")
        condition_result = None
        agent = self.condition_agent if context.scene_copy is not None else None
        from .harness.scene_condition_agent import movement
        origin, destination = movement(context,proposal) if context.scene_copy is not None else (None,None)
        needs_conditions = context.scene_copy is not None and (
            agent.needs_evaluation(origin, destination, proposal) if agent is not None else
            origin != destination or len(proposal.scene_path) > 1)
        if needs_conditions and agent is None:
            raise ReviewRequired("scene movement requires a dedicated condition Agent")
        cached = agent.approved(context) if needs_conditions else None
        decision = cached or self.reviewer.review(context.model_copy(deep=True), proposal.model_copy(deep=True))
        decision = SettlementReviewDecision.model_validate(decision.model_dump())
        if decision.request_hash != context.request_hash:
            raise SettlementConflict("review is bound to a different request")
        if decision.verdict != "approve":
            error = ReviewRejected("settlement was not approved")
            error.decision = decision
            raise error
        if needs_conditions:
            condition_result = agent.evaluate(context,proposal,decision)
        # No database transaction is held while the reviewer reasons.
        with self.work_factory() as work:
            try:
                saved, current, guard = self._prepare(work, actor, session_id, turn_id, execution_id, expected_revision, proposal)
                if saved is not None:
                    return saved
                RuntimeBudget.require_saved_in(work, session_id, turn_id)
                if current.request_hash != decision.request_hash:
                    raise SettlementConflict("review inputs changed before commit")
                editor = RoomStateService.for_turn(work, actor, session_id, guard.record.character_id,
                    expected_state_version=proposal.expected_state_version)
                memory = MemoryService.for_settlement(work, guard, editor)
                self.checks.apply_in(work, guard, editor)
                for step in proposal.steps:
                    self._apply_step(editor, memory, step)
                if condition_result is not None:
                    from .scenario_copy_service import ScenarioCopyService
                    ScenarioCopyService.apply(work,session_id,memory.release,context.scene_copy.content_hash,
                        origin=origin,destination=destination,result=condition_result,turn_id=turn_id,proposal_hash=proposal.content_hash,
                        path=proposal.scene_path or None)
                elif proposal.scene_path:
                    from .scenario_copy_service import ScenarioCopyService
                    ScenarioCopyService.mark_visits(work, session_id, memory.release, context.scene_copy.content_hash,
                        proposal.scene_path)
                editor.touch()
                receipt = SettlementReceipt(receipt_id=receipt_id(session_id, turn_id), session_id=session_id,
                    turn_id=turn_id, user_id=actor.user_id, character_id=guard.record.character_id,
                    release_id=current.release_id, bundle_hash=current.bundle_hash, state_version=editor.state_version,
                    proposal_hash=proposal.content_hash, review=decision, proposal=proposal)
                work.events.append(GameEventRecord(session_id=session_id, event_id=receipt.receipt_id,
                    turn_id=turn_id, state_version=receipt.state_version, category="world_change",
                    payload=receipt.model_dump(mode="json")))
                if proposal.combat:
                    from .combat_handoff import enqueue
                    enqueue(work, guard.record, receipt)
                guard.complete(settlement_event_id=receipt.receipt_id)
                work.commit()
                return receipt
            except Exception:
                # Repositories and editors already poison failures. Also guard
                # pure-domain errors caught inside this composition boundary.
                work.mark_rollback_only()
                raise

    def narration_input(self, claim):
        with self.work_factory() as work:
            job, _ = JobService._current(work, claim)
            if job.kind != "narration":
                raise AccessDenied("only narration jobs can read approved disclosure")
            record_id = job.input_refs.get("settlement_event_id")
            if record_id is None:
                raise SettlementConflict("narration job has no approved settlement reference")
            receipt = receipt_from_record(work.events.get(job.session_id, record_id))
            if receipt is None or receipt.turn_id != job.turn_id or receipt.receipt_id != receipt_id(job.session_id, job.turn_id):
                raise SettlementConflict("narration settlement reference disagrees")
            return NarrationInput(receipt_id=receipt.receipt_id, session_id=receipt.session_id,
                turn_id=receipt.turn_id, state_version=receipt.state_version, disclosures=receipt.proposal.disclosures)
