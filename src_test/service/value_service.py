"""Resolve existing numeric fields. Only the settlement editor persists changes."""
from dataclasses import dataclass
from math import isfinite

from src_test.domain.game.room_state import FIELD_LABELS, StateNotFound
from src_test.domain.game.settlement import ConstraintViolation, ModifyValue


LABELS = {
    **FIELD_LABELS,
    "hit_points": "生命值",
    "magic_points": "魔法值",
    "sanity": "理智",
    "quantity": "数量",
    "durability": "耐久度",
    "brawl": "斗殴",
    "dodge": "闪避",
    "charm": "魅惑",
    "persuade": "说服",
    "fast_talk": "话术",
    "intimidate": "恐吓",
    "handgun": "手枪",
    "stealth": "潜行",
    "credit_rating": "信用评级",
    "mythos": "克苏鲁神话",
    "first_aid": "急救",
    "jump": "跳跃",
    "climb": "攀爬",
}
ALIASES = {
    **{label: key for key, label in LABELS.items()},
    "hp": "hit_points",
    "mp": "magic_points",
    "san": "sanity",
    "理智值": "sanity",
    "格斗（斗殴）": "brawl",
    "幸运值": "luck",
    "血量": "hit_points",
}


@dataclass(frozen=True)
class Field:
    section: str
    key: str
    current: int | float
    maximum: int | None = None


def target(states, actor, text):
    """Resolve against this room only. An ambiguous display name must not select a random record."""
    if text in ("当前调查员", "调查员", "自己"):
        return "character", actor
    if text in ("world", "世界"):
        return "world", "current"
    exact, names = [], []
    for row in states:
        if row.namespace not in ("character", "npc", "inventory"):
            continue
        data = row.payload
        if row.namespace == "character":
            data = data["current"]["sheet"]
        if row.entity_id == text:
            exact.append((row.namespace, row.entity_id))
        elif data.get("name") == text:
            names.append((row.namespace, row.entity_id))
    matches = exact or names
    if len(matches) > 1:
        raise ConstraintViolation("ambiguous_value_target")
    if matches and matches[0][0] == "character" and matches[0][1] != actor:
        raise ConstraintViolation("value_target_not_controlled")
    return matches[0] if matches else None


def _existing(section, values, key, maximum=None):
    value = values.get(key)
    if type(value) is int or (type(value) is float and isfinite(value)):
        return Field(section, key, value, maximum)
    return None


def _setup(editor):
    try:
        return editor.gameplay().value.encounter
    except StateNotFound:
        return None


def locate(editor, kind, entity, field):
    """Only allow game fields, never traverse arbitrary paths or edit record metadata."""
    key = ALIASES.get(field.casefold(), field.casefold())
    if kind == "character":
        sheet = editor.character(entity).value.current.sheet
        if key in type(sheet.vitals).model_fields:
            maximum = None
            if key == "hit_points":
                setup = _setup(editor)
                if setup:
                    maximum = next((p.max_hp for p in setup.investigators if p.character_id == entity), None)
            return _existing("vitals", sheet.vitals.model_dump(), key, maximum)
        for section in ("skills", "attributes"):
            value = _existing(section, getattr(sheet, section), key)
            if value:
                return value
        return None
    if kind == "world":
        if entity != "current":
            raise ConstraintViolation("invalid_world_target")
        obj = editor.world().value
    elif kind == "inventory":
        obj = editor.item(entity).value
        if key == "quantity":
            return Field("quantity", key, obj.quantity)
    else:
        obj = editor.npc(entity).value
        if key == "hit_points":
            setup = _setup(editor)
            rules = [d for d in setup.duels if d.npc_id == entity] if setup else []
            if len(rules) > 1:
                raise ConstraintViolation("ambiguous_value_target")
            if rules:
                state = editor.encounter()
                duel = state.value.duels.get(rules[0].id) if state else None
                return Field("duel", rules[0].id, duel.npc_hp, rules[0].npc_hp) if duel else None
    # NPCs may have a flat variable or a previously recorded group of character values.
    keys = {key, field.casefold()}
    if key == "hit_points":
        keys.add("hp")
    if key == "magic_points":
        keys.add("mp")
    if key == "sanity":
        keys.add("san")
    sections = {"variables": obj.variables}
    if kind == "npc":
        for group in ("skills", "attributes", "vitals"):
            if isinstance(obj.variables.get(group), dict):
                sections[group] = obj.variables[group]
    options = []
    for section, values in sections.items():
        for k in keys:
            maximum = None
            if key == "hit_points":
                maximum = values.get("max_hp", obj.variables.get("max_hp"))
                if maximum is None and kind == "npc" and "vitals" in sections:
                    maximum = sections["vitals"].get("max_hp")
                if type(maximum) is not int or maximum <= 0:
                    maximum = None
            match = _existing(section, values, k, maximum)
            if match:
                options.append(match)
    if len(options) > 1:
        raise ConstraintViolation("ambiguous_value_field")
    return options[0] if options else None


def calculate(slot, operation, amount):
    if isinstance(slot.current, int) and type(amount) is not int:
        raise ConstraintViolation("integer_value_required")
    result = slot.current + amount if operation == "add" else amount
    if isinstance(result, float) and not isfinite(result):
        raise ConstraintViolation("invalid_numeric_value")
    if slot.section != "variables" or slot.key in (
        "hp",
        "hit_points",
        "mp",
        "magic_points",
        "san",
        "sanity",
        "luck",
        "durability",
    ):
        result = max(0, result)
    if slot.maximum is not None:
        result = min(slot.maximum, result)
    return result


def check_effects(kind, slot, checks):
    for check in checks:
        effect = check.outcome.effect
        encounter = check.outcome.encounter
        if kind == "character":
            reward = check.outcome.reward
            if reward and (
                (reward.sanity and slot.section == "vitals" and slot.key == "sanity")
                or (reward.mythos and slot.section == "skills" and slot.key == reward.mythos_skill)
            ):
                raise ConstraintViolation("value_already_settled_by_check")
        if kind == "character" and slot.section == "vitals" and effect and effect.resource == slot.key:
            raise ConstraintViolation("value_already_settled_by_check")
        if slot.section == "duel" and encounter and encounter.duel_id == slot.key:
            raise ConstraintViolation("value_already_settled_by_check")


def authorize(editor, actor, kind, entity):
    if kind == "character" and entity != actor:
        raise ConstraintViolation("value_target_not_controlled")
    if kind == "inventory":
        holder = editor.item(entity).value.holder
        if holder.kind == "character" and holder.id != actor:
            raise ConstraintViolation("value_target_not_controlled")


def plan(editor, kind, entity, request, evidence, checks):
    slot = locate(editor, kind, entity, request.field)
    if slot is None:
        raise ConstraintViolation("value_record_changed")
    check_effects(kind, slot, checks)
    return ModifyValue(
        target_kind=kind,
        target_id=entity,
        field=request.field,
        operation=request.operation,
        amount=request.value,
        before=slot.current,
        after=calculate(slot, request.operation, request.value),
        reason=request.reason,
        evidence=evidence,
    )


def apply(editor, step, checks=()):
    kind, entity = step.target_kind, step.target_id
    slot = locate(editor, kind, entity, step.field)
    if (
        slot is None
        or slot.current != step.before
        or calculate(slot, step.operation, step.amount) != step.after
    ):
        raise ConstraintViolation("value_record_changed")
    check_effects(kind, slot, checks)
    if step.before == step.after:
        return
    key, new = slot.key, step.after
    if kind == "character":
        row = editor.character(entity)
        current = row.value.current
        sheet = current.sheet
        data = getattr(sheet, slot.section)
        updated = data.model_copy(update={key: new}) if slot.section == "vitals" else {**data, key: new}
        sheet = sheet.model_copy(update={slot.section: updated})
        editor.update_character(
            entity, current.model_copy(update={"sheet": sheet}), expected_version=row.version
        )
    elif slot.section == "duel":
        row = editor.encounter()
        duel = row.value.duels[key]
        rules = next(d for d in _setup(editor).duels if d.id == key)
        if duel.npc_status == "dead" and new > 0:
            raise ConstraintViolation("cannot_restore_dead_character")
        patch = {"npc_hp": new}
        if new == 0:
            patch["npc_status"] = rules.npc_zero_hp
        duels = {**row.value.duels, key: duel.model_copy(update=patch)}
        editor.put_encounter(row.value.model_copy(update={"duels": duels}), expected_version=row.version)
    else:
        if kind == "world":
            row = editor.world()
        elif kind == "npc":
            row = editor.npc(entity)
        else:
            row = editor.item(entity)
            if slot.section == "quantity":
                editor.put_item(
                    entity, row.value.model_copy(update={"quantity": new}), expected_version=row.version
                )
                return
        variables = dict(row.value.variables)
        if slot.section == "variables":
            variables[key] = new
        else:
            variables[slot.section] = {**variables[slot.section], key: new}
        updated = row.value.model_copy(update={"variables": variables})
        if kind == "world":
            editor.put_world(updated, expected_version=row.version)
        elif kind == "npc":
            editor.put_npc(entity, updated, expected_version=row.version)
        else:
            editor.put_item(entity, updated, expected_version=row.version)
