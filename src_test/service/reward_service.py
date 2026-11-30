"""Compute and commit reviewed rewards against already established room facts."""

from src_test.domain.dice.trusted import parse_expression
from src_test.domain.game.checks import CheckConflict, CheckOutcome, UnsupportedRule
from src_test.domain.game.rewards import CashFee, FeePayment, MythosGain, RewardEffect, RewardReceipt, ScoreChange
from src_test.domain.scenario.preparation import digest
from .runtime_history import read_history


def reward_key(character_id, policy_id):
    return "reward-" + digest([character_id, policy_id])


def reserved_payers(setup):
    if setup is None:
        return set()
    return {p.effect.from_account for p in setup.policies if isinstance(p.effect, CashFee)}


def available(setup, runtime, sheet):
    return (sheet.vitals.hit_points > 0 and sheet.vitals.sanity > 0
            and not set(setup.unavailable_conditions).intersection(runtime.conditions))


def _facts(work, turn, policy):
    needed = set(policy.required_events) | set(policy.disqualifying_events)
    effect = policy.effect
    if isinstance(effect, CashFee) and effect.deduction is not None:
        needed.add(effect.deduction.event_id)
    facts, owners = {}, {}
    for row in read_history(work, turn.session_id):
        if (row.definition_id not in needed or row.turn_id is None
                or row.category not in ("observation", "npc_statement", "world_change")
                or row.payload.get("record_type") != "occurrence"):
            continue
        if row.turn_id not in owners:
            owner = work.turns.get(turn.session_id, row.turn_id)
            owners[row.turn_id] = owner.character_id if owner and owner.status == "completed" else None
        if owners[row.turn_id] == turn.character_id:
            facts[row.definition_id] = row.event_id
    return facts


def project_sheet(sheet, reward):
    if reward is None:
        return sheet
    if reward.mythos is not None:
        if sheet.skills.get(reward.mythos_skill) != reward.mythos.before:
            raise CheckConflict("Mythos changed since reward calculation")
        sheet = sheet.model_copy(update={"skills": {**sheet.skills, reward.mythos_skill: reward.mythos.after}})
    if reward.sanity is not None:
        if sheet.vitals.sanity != reward.sanity.before:
            raise CheckConflict("SAN changed since reward calculation")
        sheet = sheet.model_copy(update={"vitals": sheet.vitals.model_copy(update={"sanity": reward.sanity.after})})
    return sheet


def project_payment(state, payment):
    if payment is None:
        return state
    accounts = {a.id: a for a in state.accounts}
    source, target = accounts.get(payment.from_account), accounts.get(payment.to_account)
    if (source is None or target is None or source.id == target.id
            or (source.cents, target.cents) != (payment.expected_from_cents, payment.expected_to_cents)
            or payment.cents > source.cents):
        raise CheckConflict("reward funding changed")
    accounts[source.id] = source.model_copy(update={"cents": source.cents - payment.cents})
    accounts[target.id] = target.model_copy(update={"cents": target.cents + payment.cents})
    return state.model_copy(update={"accounts": tuple(accounts[a.id] for a in state.accounts)})


def calculate_reward(work, turn, plan, state, committed_encounter, projected_encounter, runtime, sheet,
                     prior_records, random_below):
    setup = state.rewards
    if setup is None:
        raise UnsupportedRule("reward rules are not enabled in this room")
    actor = next((a for a in setup.investigators if a.character_id == turn.character_id), None)
    policy = next((p for p in setup.policies if p.id == plan.policy_id), None)
    if actor is None or policy is None:
        raise UnsupportedRule("reward is not configured for this investigator")
    if (work.states.get(turn.session_id, "gameplay", reward_key(actor.character_id, policy.id))
            or any(c.outcome.reward and c.outcome.reward.policy_id == policy.id for c in prior_records)):
        raise CheckConflict("reward already claimed or calculated")
    current = projected_encounter.investigators.get(actor.character_id) if projected_encounter else None
    if not available(setup, runtime, sheet) or (current and current.injury in ("dead", "dying")):
        raise CheckConflict("investigator is unavailable for this reward")
    if policy.required_exposure_group is not None and (
            current is None or policy.required_exposure_group not in current.exposures):
        raise CheckConflict("reward requires the bound SAN effect")
    if policy.requires_insanity:
        earlier = committed_encounter.investigators.get(actor.character_id) if committed_encounter else None
        if earlier is None or earlier.insanity is None:
            raise CheckConflict("reward requires a committed temporary insanity episode")
    facts = _facts(work, turn, policy)
    if not set(policy.required_events) <= facts.keys() or set(policy.disqualifying_events) & facts.keys():
        raise CheckConflict("reward lacks qualifying committed occurrences")
    ids = [facts[event_id] for event_id in policy.required_events]
    effect = policy.effect
    mythos, sanity, payment, dice = None, None, None, ()
    skill, san = sheet.skills[actor.mythos_skill], sheet.vitals.sanity
    if isinstance(effect, MythosGain):
        gain = min(99, skill + effect.points)
        mythos = ScoreChange(before=skill, after=gain)
        sanity = ScoreChange(before=san, after=min(san, 99 - gain))
        value = gain - skill
    elif isinstance(effect, CashFee):
        accounts = {a.id: a for a in state.accounts}
        payer, wallet = accounts[effect.from_account], accounts[actor.wallet]
        value = effect.cents
        if effect.deduction is not None and effect.deduction.event_id in facts:
            value -= effect.deduction.cents
            ids.append(facts[effect.deduction.event_id])
        if payer.cents < value:
            raise CheckConflict("reward account has insufficient funds")
        payment = FeePayment(from_account=payer.id, to_account=wallet.id, cents=value,
                             expected_from_cents=payer.cents, expected_to_cents=wallet.cents)
    else:
        value, dice = parse_expression(effect.expression).roll(random_below)
        sanity = ScoreChange(before=san, after=min(san + value, 99 - skill))
    reward = RewardEffect(policy_id=policy.id, occurrence_ids=tuple(ids), mythos_skill=actor.mythos_skill,
                          mythos=mythos, sanity=sanity, payment=payment)
    return CheckOutcome(value=value, dice=dice, reward=reward)


def save_rewards(editor, character_id, records):
    payments = [record for record in records if record.outcome.reward is not None]
    if not payments:
        return
    stored = editor.gameplay()
    projected = stored.value
    for record in payments:
        effect = record.outcome.reward
        projected = project_payment(projected, effect.payment)
        editor.put_reward(reward_key(character_id, effect.policy_id),
                          RewardReceipt(character_id=character_id, check_id=record.check_id, effect=effect))
    if projected != stored.value:
        editor.put_gameplay(projected, expected_version=stored.version)
