"""Translate between room variables and the combat engine without duplicating stats."""
from demos.combat.src import names, setup
from demos.combat.src.contracts import DemoError
from src_test.domain.game.room_state import FIELD_LABELS

LABELS = {**FIELD_LABELS, **names.ATTRIBUTES, **names.SKILLS,
          "stealth": "潜行", "persuade": "说服", "charm": "魅惑", "credit_rating": "信用评级",
          "斗殴": "格斗（斗殴）"}
# Keep the room's long attribute keys for modify_value and its other readers.
KEYS = {label: key for key, label in {**names.ATTRIBUTES, **names.SKILLS, **FIELD_LABELS}.items()}
GROUPS = ("attributes", "skills")


def _locations(sheet):
    """Find each statistic's existing storage location, including older flat NPCs."""
    slots = {}
    for group in (*GROUPS, "vitals", None):
        values = sheet if group is None else sheet.get(group, {})
        if not isinstance(values, dict):
            raise DemoError("人物卡数值分组无效。", 422)
        for key, value in values.items():
            if key in ("hp", "hit_points", "max_hp") and group in ("vitals", None):
                label = "max_hp" if key == "max_hp" else "hp"
            elif group in GROUPS or key in LABELS or key in KEYS:
                label = LABELS.get(key, key)
            else:
                continue
            if label in slots:
                raise DemoError("人物卡有重复数值，请核对。", 422)
            slots[label] = (values, key)
    return slots


def combat_values(sheet):
    slots = _locations(sheet)
    values = {label: group[key] for label, (group, key) in slots.items()}
    hp = values.pop("hp", None)
    maximum = values.pop("max_hp", None)
    if hp is not None and (type(hp) is not int or hp < 0):
        raise DemoError("人物生命记录无效。", 422)
    # An explicit zero can be a disabled actor. Never infer a zero maximum.
    if maximum is None and hp:
        maximum = hp
    if maximum is not None and (type(maximum) is not int or maximum <= 0 or (hp or 0) > maximum):
        raise DemoError("人物生命记录与上限不符。", 422)
    for label in setup.CORE:
        if label in values and (type(values[label]) is not int or not 1 <= values[label] <= 100):
            raise DemoError("已登记的战斗数值超出引擎支持范围，请核对" + label + "。", 422)
    return {k: n for k, n in values.items() if type(n) is int and 1 <= n <= 100}, hp, maximum


def store_card(sheet, actor):
    """Write only permanent combat values. Never copy round counters or generated IDs."""
    slots = _locations(sheet)
    # Keep newly added bounds next to existing HP, even with unrelated nested vitals.
    group, _ = slots.get("hp", slots.get("max_hp", (sheet.get("vitals", sheet), None)))
    for label in ("hp", "max_hp"):
        values, key = slots.get(label, (group, label))
        values[key] = actor[label]
    for key, label in names.ATTRIBUTES.items():
        if key in actor:
            _store_stat(sheet, slots, "attributes", label, actor[key])
    for key, label in actor["skill_labels"].items():
        _store_stat(sheet, slots, "skills", label, actor["skills"][key])


def _store_stat(sheet, slots, section, label, value):
    if label in slots:
        group, key = slots[label]
        group[key] = value
    else:
        sheet.setdefault(section, {})[KEYS.get(label, label)] = value
