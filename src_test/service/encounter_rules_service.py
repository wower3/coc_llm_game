"""Calculate bounded encounter effects from the locked room and saved checks."""

from src_test.domain.dice.adjudication import (
    CoverInput, MeleeInput, PercentileRoll, SanityFollowupInput,
    resolve_cover, resolve_melee, resolve_sanity_followup,
)
from src_test.domain.dice.trusted import parse_expression, roll_percentile
from src_test.domain.game.checks import (
    CheckConflict, CheckOutcome, ResourceEffect, SanityPlan, SavedRoll, UnsupportedRule,
)
from src_test.domain.game.encounter_rules import (
    AdvanceRoundPlan, CauseSanityPlan, CheckedSanLoss, CombatPlan, EncounterEffect, InsanityEpisode,
)
from src_test.domain.scenario.preparation import digest
from .confirmed_rolls import roll_number, roll_test


def project_encounter(state, record):
    effect = record.outcome.encounter
    if effect is None:
        return state
    if state is None or digest(state.model_dump(mode="json")) != effect.before_hash:
        raise CheckConflict("encounter state changed since calculation")
    investigators = {**state.investigators, record.character_id: effect.investigator}
    duels = state.duels
    if effect.duel_id is not None:
        if effect.duel_id not in duels or effect.duel is None:
            raise CheckConflict("saved duel effect does not match the room")
        duels = {**duels, effect.duel_id: effect.duel}
    return state.model_copy(update={"investigators": investigators, "duels": duels})


def _percentile(roll):
    return PercentileRoll(value=roll.value, target=roll.target)


def _target(values, key):
    value = values.get(key)
    if value is None or not 1 <= value <= 100:
        raise UnsupportedRule("encounter target is missing or outside 1–100")
    return value


def _dice(expression, random_below):
    value, dice = parse_expression(expression).roll(random_below)
    return SavedRoll(value=value, dice=dice)


def _result(base, actor, rolls, *, primary=None, resource=None, duel_id=None, duel=None,
            damage_by=None, attack_forfeited=False):
    update = {
        "encounter": EncounterEffect(
            before_hash=digest(base.model_dump(mode="json")), investigator=actor,
            duel_id=duel_id, duel=duel, damage_by=damage_by, attack_forfeited=attack_forfeited,
        ),
        "related_rolls": {
            name: SavedRoll.model_validate(roll.model_dump(include=set(SavedRoll.model_fields)))
            for name, roll in rolls.items()
        },
        "effect": resource,
    }
    return (primary or CheckOutcome(value=0)).model_copy(update=update)


def _npc_damage(rules, duel, amount, attack):
    hp = max(0, duel.npc_hp - amount)
    fists_only = duel.fists_only and attack == "fist"
    status = duel.npc_status
    if hp == 0:
        status = rules.npc_zero_hp
    elif fists_only and rules.fist_knockout_at is not None and rules.npc_hp - hp >= rules.fist_knockout_at:
        status = "unconscious"
    return duel.model_copy(update={"npc_hp": hp, "fists_only": fists_only, "npc_status": status})


def _investigator_damage(sheet, actor, amount, rules, random_below, rolls, control):
    maximum = rules.max_hp
    before = sheet.vitals.hit_points
    after = max(0, before - amount)
    single_major_wound = amount * 2 >= maximum
    major_wound = actor.major_wound or single_major_wound
    injury = actor.injury
    if amount >= maximum:
        injury = "dead"
    elif after == 0:
        injury = "dying" if major_wound else "unconscious"
    elif single_major_wound and injury == "active":
        roll = roll_test(control, "constitution", "重伤体质检定",
                         lambda: roll_percentile(random_below, _target(sheet.attributes, rules.constitution)), required=True)
        if roll is not None:
            rolls["constitution"] = roll
            if not roll.passed:
                injury = "unconscious"
    resource = ResourceEffect(resource="hit_points", before=before, after=after)
    due = None
    if injury == "dying":
        due = actor.dying_check_round or actor.round + 1
    return actor.model_copy(update={"injury": injury, "major_wound": major_wound,
                                    "dying_check_round": due}), resource


def _combat(plan, setup, state, actor, character, sheet, editor, random_below, control):
    rules = next((rule for rule in setup.duels
                  if rule.id == plan.duel_id and rule.character_id == actor.character_id), None)
    if rules is None:
        raise UnsupportedRule("duel is not configured for this investigator")
    duel = state.duels[rules.id]
    investigator = state.investigators[actor.character_id]
    before_duel, before_investigator = duel, investigator
    npc = editor.npc(rules.npc_id).value
    if character.current.location_id is None or npc.location_id != character.current.location_id:
        raise CheckConflict("combatants do not share a recorded location")
    pc_attacks = plan.initiator == "investigator"
    firearm = plan.attack == "firearm"
    allowed_responses = ("cover", "none") if firearm else ("dodge", "fight_back", "none")
    allowed_attacks = ("fist", "firearm") if pc_attacks else ("claw",)
    if plan.response not in allowed_responses or plan.attack not in allowed_attacks:
        raise UnsupportedRule("attack and response do not match the configured combatants")
    if investigator.injury == "dead" or duel.npc_status == "dead":
        raise CheckConflict("a combatant is dead")
    pc_active = (investigator.injury == "active" and sheet.vitals.hit_points > 0
                 and "unconscious" not in character.current.conditions)
    npc_active = duel.npc_status == "active" and "unconscious" not in npc.conditions
    if not (pc_active if pc_attacks else npc_active):
        raise CheckConflict("the initiator cannot attack")
    if plan.response != "none" and not (npc_active if pc_attacks else pc_active):
        raise CheckConflict("the defender cannot respond")
    if rules.investigator_first and not duel.opened and not pc_attacks:
        raise CheckConflict("the configured first exchange belongs to the investigator")
    if firearm:
        if rules.firearm is None:
            raise UnsupportedRule("firearm is not configured for this duel")
        item = editor.item(rules.firearm.item_id).value
        if item.quantity < 1 or item.holder.kind != "character" or item.holder.id != actor.character_id:
            raise CheckConflict("the configured firearm is not held")
    if pc_attacks:
        if investigator.last_attack_round == investigator.round:
            raise CheckConflict("investigator attack already used in this round")
        investigator = investigator.model_copy(update={"last_attack_round": investigator.round})
    else:
        if duel.last_npc_attack_round == investigator.round:
            raise CheckConflict("NPC attack already used in this round")
        duel = duel.model_copy(update={"last_npc_attack_round": investigator.round})
        if duel.npc_cover_debt:
            duel = duel.model_copy(update={"npc_cover_debt": False})
            return _result(state, investigator, {}, duel_id=rules.id, duel=duel,
                           damage_by="none", attack_forfeited=True)
    duel = duel.model_copy(update={"opened": True})

    rolls = {}
    penalty = 0
    if plan.response == "cover":
        cover = roll_test(control, "cover", "对手寻找掩护检定",
                          lambda: roll_percentile(random_below, rules.npc_dodge), required=True)
        if cover is not None:
            rolls["cover"] = cover
            cover_result = resolve_cover(CoverInput(dodge=_percentile(cover)))
            penalty = cover_result.shot_penalty_dice
            if rules.cover_forfeits_attack and cover_result.forfeits_next_attack:
                duel = duel.model_copy(update={"npc_cover_debt": True})
    if pc_attacks:
        attack_skill = rules.firearm.skill if firearm else actor.brawl
        attack_target = _target(sheet.skills, attack_skill)
    else:
        attack_target = rules.npc_claw
    attack_roll = roll_test(control, "attack", "调查员攻击检定" if pc_attacks else "对手攻击检定",
                            lambda: roll_percentile(random_below, attack_target, penalty=penalty),
                            required=not pc_attacks or bool(rolls))
    if attack_roll is None:
        if not rolls:
            return None
        cover_only = before_duel.model_copy(update={"npc_cover_debt": duel.npc_cover_debt})
        return _result(state, before_investigator, rolls, duel_id=rules.id, duel=cover_only, damage_by="none")
    rolls["attack"] = attack_roll
    damage_by = "attacker" if attack_roll.passed else "none"
    if plan.response in ("dodge", "fight_back"):
        if pc_attacks:
            defend_target = rules.npc_dodge if plan.response == "dodge" else rules.npc_claw
        else:
            skill = actor.dodge if plan.response == "dodge" else actor.brawl
            defend_target = _target(sheet.skills, skill)
        label = "闪避检定" if plan.response == "dodge" else "反击检定"
        defense = roll_test(control, "defense", label, lambda: roll_percentile(random_below, defend_target), required=True)
        if defense is not None:
            rolls["defense"] = defense
            contest = resolve_melee(MeleeInput(attacker=_percentile(attack_roll),
                                               defender=_percentile(defense), response=plan.response))
            damage_by = contest.damage_by
            if damage_by == "defender" and not rules.fight_back_deals_damage:
                damage_by = "none"

    resource = None
    if damage_by != "none":
        hits_npc = pc_attacks == (damage_by == "attacker")
        weapon = plan.attack if damage_by == "attacker" else ("fist" if hits_npc else "claw")
        expression = {"fist": rules.fist_damage, "claw": rules.claw_damage,
                      "firearm": rules.firearm.damage if rules.firearm else None}[weapon]
        damage = roll_number(control, "damage", "伤害", lambda: _dice(expression, random_below))
        rolls["damage"] = damage
        if hits_npc:
            duel = _npc_damage(rules, duel, damage.value, weapon)
        else:
            investigator, resource = _investigator_damage(
                sheet, investigator, damage.value, actor, random_below, rolls, control)
    return _result(state, investigator, rolls, primary=attack_roll, resource=resource,
                   duel_id=rules.id, duel=duel, damage_by=damage_by)


def calculate_encounter(request, setup, state, character_id, character, sheet, editor, random_below, basic, *, rolls=None):
    actor = next((binding for binding in setup.investigators if binding.character_id == character_id), None)
    if actor is None:
        raise UnsupportedRule("investigator has no encounter rules")
    plan = request.plan
    if isinstance(plan, CombatPlan):
        return _combat(plan, setup, state, actor, character, sheet, editor, random_below, rolls)
    investigator = state.investigators[character_id]
    if isinstance(plan, AdvanceRoundPlan):
        primary = None
        injury = investigator.injury
        due = investigator.dying_check_round
        if injury == "dying" and due is not None and investigator.round >= due:
            primary = roll_test(rolls, "dying_constitution", "濒死体质检定",
                                lambda: roll_percentile(random_below, _target(sheet.attributes, actor.constitution)), required=True)
            if primary is None:
                return None
            if not primary.passed:
                injury = "dead"
                due = None
        investigator = investigator.model_copy(update={"round": investigator.round + 1,
                                                        "injury": injury, "dying_check_round": due})
        return _result(state, investigator, {"dying_constitution": primary} if primary else {}, primary=primary)

    if not isinstance(plan, CauseSanityPlan):
        raise UnsupportedRule("unknown encounter calculation")
    cause = next((value for value in setup.sanity_causes if value.id == plan.cause_id), None)
    if cause is None:
        raise UnsupportedRule("SAN cause has no approved opening rule")
    if set(cause.exposure_groups).intersection(investigator.exposures):
        raise CheckConflict("a configured SAN exposure group has already been used")
    if investigator.injury == "dead":
        raise CheckConflict("a dead investigator cannot receive a SAN exposure")
    before = sheet.vitals.sanity
    if not 1 <= before <= 99:
        raise UnsupportedRule("SAN needs separate review before another exposure")
    if isinstance(cause.loss, CheckedSanLoss):
        check = request.model_copy(update={"plan": SanityPlan(
            kind="sanity", success_loss=cause.loss.success, failure_loss=cause.loss.failure)})
        primary = roll_test(rolls, "sanity", "理智检定", lambda: basic(check, sheet), required=True)
        if primary is None:
            return None
        loss = primary.loss
    else:
        rolled = roll_number(rolls, "sanity_loss", "理智损失", lambda: _dice(cause.loss.expression, random_below))
        loss = rolled.value
        primary = CheckOutcome(value=loss, loss=loss, dice=rolled.dice)
    followup = resolve_sanity_followup(SanityFollowupInput(before=before, loss=loss))
    investigator = investigator.model_copy(update={"exposures": (*investigator.exposures, *cause.exposure_groups)})
    related = {}
    if followup.intelligence_required and not followup.sanity_zero_review:
        intelligence = roll_test(rolls, "intelligence", "理智冲击后的智力检定",
                                 lambda: roll_percentile(random_below, _target(sheet.attributes, actor.intelligence)), required=True)
        if intelligence is not None:
            related["intelligence"] = intelligence
        if intelligence is not None and resolve_sanity_followup(SanityFollowupInput(
                before=before, loss=loss, intelligence=_percentile(intelligence))).temporary_insanity == "triggered":
            hours = roll_number(rolls, "insanity_hours", "临时疯狂持续小时", lambda: _dice("1d10", random_below))
            rounds = roll_number(rolls, "bout_rounds", "发作持续轮数", lambda: _dice("1d10", random_below))
            related.update(insanity_hours=hours, bout_rounds=rounds)
            until_elapsed = editor.world().value.elapsed_minutes + 60 * hours.value
            previous = investigator.insanity
            if previous is not None:
                until_elapsed = max(until_elapsed, previous.until_elapsed)
            episode = InsanityEpisode(cause_id=cause.id, until_elapsed=until_elapsed,
                                      bout=cause.bout, bout_until_round=investigator.round + rounds.value)
            investigator = investigator.model_copy(update={"insanity": episode})
    primary = primary.model_copy(update={"followups": ("sanity_zero_review",) if followup.sanity_zero_review else ()})
    return _result(state, investigator, related, primary=primary,
                   resource=ResourceEffect(resource="sanity", before=before, after=followup.after))
