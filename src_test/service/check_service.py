"""Persist calculations before exposing them; apply their effects in settlement."""

from hashlib import sha256
import json
from secrets import randbelow
from typing import Callable
from uuid import uuid4

from src_test.domain.dice.trusted import parse_expression, percentile_digits, roll_percentile, success_level, validate_check_plan
from src_test.domain.dice.adjudication import SanityFollowupInput, resolve_sanity_followup
from src_test.domain.game.access import AccessDenied, Principal
from src_test.domain.game.checks import (
    RULES_VERSION, CheckConflict, CheckOutcome, CheckRecord, CheckRequest, CheckUnitOfWork,
    DicePlan, MagicSpendPlan, PercentilePlan, PercentileTargetUnavailable, ResourceEffect, SanityPlan, UnsupportedRule,
)
from src_test.domain.game.room_state import CharacterRuntime, StateNotFound, Vitals
from src_test.domain.game.encounter_rules import ENCOUNTER_PLANS
from src_test.domain.game.rewards import RewardPlan
from .room_state_service import RoomStateService
from .session_service import SessionService
from .turn_service import TurnService
from .confirmed_rolls import AwaitRoll, TurnRolls, confirmation_binding, verify_confirmation
from .memory_service import MemoryReader
from .opportunity_service import prepare_opportunity, save_opportunity
from .encounter_rules_service import calculate_encounter, project_encounter
from .reward_service import calculate_reward, project_payment, project_sheet, save_rewards


def request_hash(request: CheckRequest):
    return sha256(json.dumps(request.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def apply_effect(vitals: Vitals, effect: ResourceEffect) -> Vitals:
    if getattr(vitals, effect.resource) != effect.before:
        raise CheckConflict("resource changed since this calculation")
    return Vitals.model_validate({**vitals.model_dump(), effect.resource: effect.after})


class CheckService:
    def __init__(self, work_factory: Callable[[], CheckUnitOfWork], *, random_below=randbelow, require_protocol=False):
        self.work_factory = work_factory
        self.random_below = random_below
        self.turns = TurnService(work_factory)
        self.require_protocol = require_protocol

    @staticmethod
    def _confirmed(work, turn, request):
        bound = [record for record in work.confirmations.for_turn(turn.session_id, turn.turn_id)
                 if record.private_payload.get("check_action_id") == request.action_id]
        if bound and request.confirmation_request_id != bound[-1].request_id:
            raise CheckConflict("this action must use its latest bound confirmation")
        if request.confirmation_request_id is None:
            return  # Trusted Keeper/Harness authority, never a player endpoint.
        if verify_confirmation(work, turn, request, request.confirmation_request_id) != "confirm":
            raise CheckConflict("confirmation does not authorize this calculation")

    @staticmethod
    def hidden_rule(work, session, rule_id):
        reader = MemoryReader(work, session)
        phase = None if reader.scene_mode else reader.progress().value.confirmed_phase_id
        rule = next((item for item in reader.definition.hidden_checks
                     if item.id == rule_id and (reader.scene_mode or item.phase_id == phase)), None)
        if rule is None:
            raise CheckConflict("hidden calculation is not authorized by the bound scenario and phase")
        return rule

    @staticmethod
    def _percentile_target(plan, sheet):
        if plan.field.kind == "luck":
            target = sheet.vitals.luck
        else:
            values = sheet.attributes if plan.field.kind == "attribute" else sheet.skills
            target = values.get(plan.field.key)
            if not target:
                normalized = plan.field.key.replace("-", "_").replace(".", "_")
                matches = [key for key, value in values.items() if value
                           and key.replace("-", "_").replace(".", "_") == normalized]
                suggested_key = matches[0] if plan.field.key not in values and len(matches) == 1 else None
                raise PercentileTargetUnavailable(plan.field.kind, suggested_key)
        if not target:
            raise UnsupportedRule("attribute or skill is missing or zero-valued")
        return target

    def _calculate(self, request, sheet):
        plan = request.plan
        validate_check_plan(plan)
        if isinstance(plan, DicePlan):
            value, dice = parse_expression(plan.expression).roll(self.random_below)
            return CheckOutcome(value=value, dice=dice)
        if isinstance(plan, PercentilePlan):
            target = self._percentile_target(plan, sheet)
            return roll_percentile(self.random_below, target, plan.difficulty, plan.bonus, plan.penalty)
        if isinstance(plan, MagicSpendPlan):
            before = sheet.vitals.magic_points
            if plan.points > before:
                raise UnsupportedRule("insufficient MP; automatic HP substitution is not implemented")
            return CheckOutcome(value=plan.points, passed=True,
                effect=ResourceEffect(resource="magic_points", before=before, after=before-plan.points))
        if isinstance(plan, SanityPlan):
            before = sheet.vitals.sanity
            if not 0 <= before <= 99:
                raise UnsupportedRule("SAN is outside this profile's supported range")
            value, units, tens, candidates = percentile_digits(self.random_below)
            level = success_level(value, before)
            passed = value <= before
            expression = parse_expression(plan.success_loss if passed else plan.failure_loss)
            maximized = level == "fumble"
            loss, dice = (expression.maximum, ()) if maximized else expression.roll(self.random_below)
            followup = resolve_sanity_followup(SanityFollowupInput(before=before, loss=loss))
            after = followup.after
            followups = []
            if followup.intelligence_required:
                followups.append("intelligence_check_needed")
            if followup.sanity_zero_review:
                followups.append("sanity_zero_review")
            return CheckOutcome(value=value, units=units, tens=tens, candidates=candidates,
                target=before, threshold=before, level=level, passed=passed, dice=dice, loss=loss,
                loss_maximized=maximized, followups=tuple(followups),
                effect=ResourceEffect(resource="sanity", before=before, after=after))
        raise UnsupportedRule("unsupported calculation")

    def resolve(self, session_id: str, turn_id: str, *, execution_id: str, expected_revision: int,
                request: CheckRequest) -> CheckRecord:
        """Server-only. action_id must remain stable across retries of one action."""
        with self.work_factory() as work:
            result = self.resolve_in(work, session_id, turn_id, execution_id=execution_id,
                expected_revision=expected_revision, request=request)
            work.commit()
            return result

    def resolve_in(self, work, session_id, turn_id, *, execution_id, expected_revision, request,
                   rolls=None, label=None):
        """Internal composition; caller commits result and its action receipt together."""
        try:
            digest = request_hash(request)
            session = work.sessions.lock(session_id)
            turn = work.turns.get(session_id, turn_id)
            if session is None or turn is None:
                raise AccessDenied("access denied")
            actor = Principal(user_id=turn.user_id)
            SessionService.require_actor(work, actor, session_id, turn.character_id)
            if session.rules_version != RULES_VERSION:
                raise UnsupportedRule("room is not bound to this verified rules profile")
            existing = work.checks.by_action(session_id, turn_id, request.action_id)
            if existing is not None:
                if existing.request_hash != digest or existing.character_id != turn.character_id or existing.user_id != turn.user_id:
                    raise CheckConflict("action id was already used for different calculation input")
                return existing
            guard = self.turns.for_settlement(work, session_id, turn_id,
                execution_id=execution_id, expected_revision=expected_revision)
            if request.hidden_rule is not None or self.require_protocol and request.hidden:
                rule = self.hidden_rule(work, session, request.hidden_rule)
                if not request.hidden or request.plan != rule.plan or request.confirmation_request_id or rolls is not None:
                    raise CheckConflict("hidden calculation does not match its authorized plan")
                _, public = TurnRolls.read(work, turn)
                if any(item.request.plan == request.plan for item in public.operations):
                    raise CheckConflict("calculation was already bound to a public confirmation")
            elif rolls is not None:
                if (rolls.work is not work or rolls.turn != guard.record or rolls.saved.request != request
                        or request.hidden or request.confirmation_request_id is not None):
                    raise CheckConflict("calculation does not match its saved execution")
            else:
                if self.require_protocol and (request.confirmation_request_id is None
                                              or isinstance(request.plan, ENCOUNTER_PLANS)):
                    raise CheckConflict("calculation requires player authorization through the current workflow")
                self._confirmed(work, guard.record, request)
            reservation = prepare_opportunity(work, session, guard.record, request)
            editor = RoomStateService.for_turn(work, actor, session_id, turn.character_id,
                                              expected_state_version=turn.command.expected_state_version)
            character = editor.character(turn.character_id)
            sheet = character.value.current.sheet
            prior_records = work.checks.for_turn(session_id, turn_id)
            encounter_plan = isinstance(request.plan, ENCOUNTER_PLANS)
            reward_plan = isinstance(request.plan, RewardPlan)
            encounter = (editor.encounter() if encounter_plan or reward_plan or isinstance(request.plan, SanityPlan)
                         or any(prior.outcome.encounter for prior in prior_records) else None)
            projected = encounter.value if encounter is not None else None
            if (isinstance(request.plan, SanityPlan) and projected is not None
                    and turn.character_id in projected.investigators):
                raise UnsupportedRule("this investigator uses opening-bound SAN causes")
            # Project earlier recorded effects so sequential SAN/MP operations
            # use the correct provisional resources without committing the world.
            for prior in prior_records:
                if prior.character_version != character.version or prior.applied_state_version is not None:
                    raise CheckConflict("earlier calculation no longer matches the input snapshot")
                if prior.outcome.effect is not None:
                    sheet = sheet.model_copy(update={"vitals": apply_effect(sheet.vitals, prior.outcome.effect)})
                projected = project_encounter(projected, prior)
                sheet = project_sheet(sheet, prior.outcome.reward)
            if reward_plan:
                try:
                    gameplay = editor.gameplay().value
                except StateNotFound:
                    raise UnsupportedRule("reward rules are not enabled in this room") from None
                for prior in prior_records:
                    if prior.outcome.reward is not None:
                        gameplay = project_payment(gameplay, prior.outcome.reward.payment)
                outcome = calculate_reward(work, guard.record, request.plan, gameplay,
                    encounter.value if encounter else None, projected, character.value.current,
                    sheet, prior_records, self.random_below)
                if rolls is not None and outcome.dice:
                    rolls.number("reward", "理智恢复骰", lambda: outcome)
            elif encounter_plan:
                if projected is None:
                    raise UnsupportedRule("encounter rules are not enabled in this room")
                setup = editor.gameplay().value.encounter
                if setup is None:
                    raise CheckConflict("encounter setup is missing")
                outcome = calculate_encounter(request, setup, projected,
                    turn.character_id, character.value, sheet, editor, self.random_below, self._calculate, rolls=rolls)
            elif rolls is not None and isinstance(request.plan, (DicePlan, PercentilePlan, SanityPlan)):
                validate_check_plan(request.plan)
                if isinstance(request.plan, PercentilePlan):
                    self._percentile_target(request.plan, sheet)
                if isinstance(request.plan, SanityPlan) and not 0 <= sheet.vitals.sanity <= 99:
                    raise UnsupportedRule("SAN is outside this profile's supported range")
                outcome = rolls.test("check", label, lambda: self._calculate(request, sheet))
            else:
                outcome = self._calculate(request, sheet)
            if outcome is None:
                return None
            result = work.checks.add(CheckRecord(session_id=session_id, turn_id=turn_id,
                check_id="check-" + uuid4().hex, user_id=turn.user_id, character_id=turn.character_id,
                base_state_version=turn.command.expected_state_version, character_version=character.version,
                request=request, request_hash=digest, outcome=outcome))
            save_opportunity(work, session_id, reservation, result.check_id)
            # A slow calculation must not commit after its execution lease expired.
            guard.require_current()
            return result

        except AwaitRoll:
            raise
        except Exception:
            work.mark_rollback_only()
            raise

    def apply_in(self, work: CheckUnitOfWork, guard, editor) -> tuple[CheckRecord, ...]:
        """Compose with approved facts/progress and guard.complete in ONE UoW."""
        try:
            if not guard.is_bound_to(work) or not editor.is_bound_to(work, guard.record.session_id):
                raise CheckConflict("settlement handles do not share the same transaction and room")
            turn, session = guard.require_current()
            if editor.state_version != session.state_version or session.rules_version != RULES_VERSION:
                raise CheckConflict("settlement version or rules profile changed")
            records = work.checks.for_turn(turn.session_id, turn.turn_id)
            if not records:
                return ()
            character = editor.character(turn.character_id)
            sheet = character.value.current.sheet
            encounter = editor.encounter() if any(record.outcome.encounter for record in records) else None
            projected = encounter.value if encounter is not None else None
            for record in records:
                if (record.applied_state_version is not None or record.character_id != turn.character_id
                        or record.user_id != turn.user_id or record.character_version != character.version
                        or record.base_state_version != turn.command.expected_state_version):
                    raise CheckConflict("calculation was applied or its snapshot changed")
                if record.outcome.effect is not None:
                    sheet = sheet.model_copy(update={"vitals": apply_effect(sheet.vitals, record.outcome.effect)})
                projected = project_encounter(projected, record)
                sheet = project_sheet(sheet, record.outcome.reward)
            editor.touch()
            if sheet != character.value.current.sheet:
                current = character.value.current
                value = CharacterRuntime.model_validate({**current.model_dump(), "sheet": sheet.model_dump()})
                editor.update_character(turn.character_id, value, expected_version=character.version)
            if encounter is not None and projected != encounter.value:
                editor.put_encounter(projected, expected_version=encounter.version)
            save_rewards(editor, turn.character_id, records)
            for record in records:
                work.checks.mark_applied(turn.session_id, record.check_id, editor.state_version)
            return tuple(record.model_copy(update={"applied_state_version": editor.state_version}) for record in records)
        except Exception:
            work.mark_rollback_only()
            raise
