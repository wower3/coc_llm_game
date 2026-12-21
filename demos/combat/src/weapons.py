"""Trusted CoC melee profiles: source catalogue is separate from rule bindings.

The model selects an owned item, never a skill target, DB or damage formula.
Only explicitly bound profiles execute. Database penetration is not impaling.
"""
from copy import deepcopy
from functools import lru_cache
import json
from types import MappingProxyType
from .contracts import DemoError
from .storage import fingerprint
from src_test.domain.dice.trusted import parse_expression

LABELS = {"brawl": "格斗（斗殴）", "axe": "格斗（斧）", "sword": "格斗（剑）",
          "flail": "格斗（链枷）", "spear": "格斗（矛）", "dodge": "闪避", "first_aid": "急救"}
LOADOUTS = {"club": "weapon_008", "axe": "weapon_011", "knife": "weapon_014"}
RULE_EXPLANATIONS = {
    "melee_dodge": {"title": "闪避", "text": "闪避（Dodge）是独立技能，不是格斗专长。比较双方成功等级：攻击方成功且等级严格高于闪避，攻击命中；闪避等级不低于攻击方时避开。因此常规闪避不能躲过困难成功的攻击。攻击方失败时不造成伤害，闪避本身也不造成反击伤害。"},
    "melee_fight_back": {"title": "反击", "text": "反击使用实际武器对应的格斗专长。攻击方成功且等级不低于反击方时，攻击方造成伤害；反击方成功且等级严格高于攻击方时，反击方造成普通伤害。攻击失败、反击成功时，反击仍能造成普通伤害；只有双方都失败时，双方都不造成伤害。反击不消耗自己的主动行动；即使反击为极难或大成功，也不取最大伤害、不触发穿刺。"},
    "melee_damage": {"title": "武器与伤害", "text": "普通伤害为武器伤害骰加适用DB。主动攻击以极难或大成功获胜时，非穿刺武器取最大武器伤害与最大适用DB；穿刺武器再加一次武器伤害骰，DB只取最大一次。反击始终使用普通伤害。玩家需要分别确认技能和实际伤害掷骰；固定值不伪造掷骰。当前执行器把非正合计按0伤害处理，不能反向增加HP。"},
    "weapon_skills": {"title": "武器技能", "text": "武器决定使用哪项技能，人物skills提供该项数值。徒手、普通棍棒和刀具使用格斗（斗殴）；斧、剑等使用对应专长，闪避另用Dodge。不能以较高斗殴替代较低斧技能。程序只执行已明确绑定的武器及有效技能；缺少资料或尚未支持的武器规则，应先补齐或说明边界，不改用其他技能代算。"},
}


class Catalogue:
    """Immutable process snapshot of validated definitions, never actor values."""
    def __init__(self, records, *, source):
        from demos.combat.catalogue.definitions import validate_profile
        rows={p['weapon_id']:validate_profile(p) for p in records}
        if len(rows)!=len(records) or 'unarmed' not in rows:
            raise DemoError('武器资料不完整或含重复ID。',503)
        versions={p['definition_revision'] for p in rows.values()}
        if len(versions)!=1:raise DemoError('武器资料混用了不同修订，不能开始演练。',503)
        self.revision=versions.pop()
        self.source=source
        self._records=MappingProxyType({key:json.dumps(p,ensure_ascii=False,sort_keys=True) for key,p in rows.items()})
        self.sha256=fingerprint(sorted((key,p['record_sha256']) for key,p in rows.items()))

    def record(self, ref):
        if ref not in self._records:raise DemoError('unknown_reference：武器目录没有该记录。',422)
        return json.loads(self._records[ref])

    def metadata(self):
        return {'revision':self.revision,'sha256':self.sha256,'source':self.source,'rows':len(self._records)}

    def records(self):
        return [self.record(key) for key in self._records]

    def resolve_type(self, value):
        """Trusted identities/aliases only; world existence is the director's decision."""
        needle=value.strip().casefold()
        matches=[p for p in self.records() if needle in
                 [str(x).strip().casefold() for x in (p['weapon_id'],p['name'],*p.get('aliases',[]))]]
        if len(matches)!=1:
            choices=matches or [p for p in self.records() if needle and needle in p['name'].casefold()]
            hint='。候选名称：'+'、'.join(p['name'] for p in choices[:5]) if choices else ''
            raise DemoError('unknown_weapon_type：未唯一匹配，请核对规范名称'+hint+'。本次未取得物品。',422)
        return matches[0]['weapon_id']

    def supported_types(self):
        rows=[]
        for p in self.records():
            try:profile(p['weapon_id'],self)
            except DemoError:continue
            if p['weapon_id']!='unarmed':rows.append({'profile_ref':p['weapon_id'],'name':p['name']})
        return rows


@lru_cache(maxsize=1)
def _catalogue():
    """Explicit offline source for isolated unit tests and rule audits."""
    from demos.combat.catalogue.repository import load_document
    return Catalogue(load_document()['profiles'],source='validated_export_for_tests')


def mysql_catalogue():
    """Live application requires MySQL; no silent fallback to an export."""
    from demos.combat.catalogue.repository import connection,WeaponCatalogue
    try:
        with connection() as db:records=WeaponCatalogue(db).all()
        return Catalogue(records,source='mysql_combat_weapon_profiles')
    except Exception:
        raise DemoError('武器资料库暂不可用或未通过校验，未回退旧绑定；请恢复资料后重试。',503) from None


def profile(ref, catalogue=None):
    p=(catalogue or _catalogue()).record(ref)
    # Capability guards contain no copied weapon numbers. Other categories,
    # half DB and special effects remain unavailable until implemented.
    if (p['category'] not in ('melee','unarmed') or p['skill_key'] not in LABELS
        or p['range_kind']!='touch' or p['db_mode'] not in ('full','none')
        or type(p['impaling']) is not bool or p['special_effects'] or p['area_effect']
        or p['unresolved_fields'] or not p['damage_formula']):
        raise DemoError("unsupported_weapon：该武器的技能、伤害或特殊规则尚未完整接线，不能按斗殴/普通钝器代算。", 422)
    if parse_expression(p['damage_formula']).minimum<1:raise DemoError('武器基础伤害无效。',422)
    return {'profile_ref':ref,'name':p['name'],'skill_key':p['skill_key'],
            'base_damage':p['damage_formula'],'db_mode':p['db_mode'],'impaling':p['impaling'],
            'definition_revision':p['definition_revision'],'definition_sha256':p['record_sha256']}


def make_item(profile_ref, holder, *, catalogue=None):
    (catalogue or _catalogue()).record(profile_ref)
    return {"profile_ref": profile_ref, "holder": holder, "revision": 0}


def describe(item, catalogue=None):
    catalogue=catalogue or _catalogue()
    item={k:v for k,v in item.items() if k!='description'}
    ref = item.get("profile_ref")
    try:
        p = profile(ref,catalogue)
        return {**deepcopy(item), **p, "name":item.get('name',p['name']), "supported": True,
                "skill_label": LABELS[p["skill_key"]], "damage": p["base_damage"] + ("+DB" if p["db_mode"] == "full" else "")}
    except DemoError as error:
        try:row=catalogue.record(ref)
        except DemoError:row={}
        return {**deepcopy(item), "name": item.get('name',row.get("name", "未核定武器")), "supported": False,
                "skill_used": row.get("skill_label"), "raw_damage": row.get("damage_formula"),
                "rule_constraints":[s for s in row.get('special_effects',[]) if s.get('effect')=='conditional_impaling'],
                "unsupported_reason": error.message}


def skill(actor, key):
    value = actor.get("skills", {}).get(key)
    if type(value) is not int or not 1 <= value <= 100:
        raise DemoError("unsupported_skill：缺少有效的" + LABELS.get(key, key) + "技能（当前支持1—100），不能回退为其他技能。", 422)
    return {"skill_key": key, "skill_label": LABELS[key], "target": value}


def damage_bonus(actor):
    strength, size = actor.get("str"), actor.get("siz")
    if any(type(x) is not int or x < 1 for x in (strength, size)):
        raise DemoError("unsupported_DB：缺少有效STR/SIZ，不能猜测伤害加值。", 422)
    total = strength + size
    for maximum, expression, maximum_value in ((64, "-2", -2), (84, "-1", -1), (124, "0", 0), (164, "1d4", 4), (204, "1d6", 6)):
        if total <= maximum:
            return {"expression": expression, "maximum": maximum_value}
    raise DemoError("unsupported_DB：STR+SIZ超过当前已核定的204范围，不能使用较低档代算。", 422)


def build(actor):
    # Chaosium secondary-attributes table; same verified 2..204 range as DB.
    strength, size = actor.get('str'), actor.get('siz')
    if any(type(v) is not int or v < 1 for v in (strength, size)):
        raise DemoError('unsupported_build：缺少有效力量或体型。', 422)
    for maximum, value in ((64,-2),(84,-1),(124,0),(164,1),(204,2)):
        if strength+size <= maximum:
            return value
    raise DemoError('unsupported_build：体格超出当前已核定的范围。', 422)


def bind(actor, weapon_ref, item, catalogue=None):
    p = profile(item.get("profile_ref"),catalogue)
    check = skill(actor, p["skill_key"])
    db = damage_bonus(actor) if p["db_mode"] == "full" else {"expression": "0", "maximum": 0}
    return {**check, "weapon_ref": weapon_ref, "weapon_name": item.get('name',p["name"]), "profile_ref": p["profile_ref"],
            "base_damage": p["base_damage"], "db": db, "impaling": p["impaling"],
            "definition_revision":p['definition_revision'],"definition_sha256":p['definition_sha256'],
            "item_revision": item["revision"], "holder": item["holder"], "actor_revision": actor["revision"]}


def ordinary_expression(base, db):
    return base if db == "0" else base + ("" if db.startswith("-") else "+") + db


def damage_plan(binding, extreme_attack):
    base = binding["base_damage"]
    if not extreme_attack:
        return {"expression": ordinary_expression(base, binding["db"]["expression"]), "fixed": False, "impale": False}
    maximum = parse_expression(base).maximum + binding["db"]["maximum"]
    if binding["impaling"]:
        # Add one weapon roll; the DB contributes its maximum exactly once.
        return {"expression": base + ("+" if maximum >= 0 else "") + str(maximum), "fixed": False, "impale": True}
    return {"expression": str(max(0, maximum)), "fixed": True, "impale": False}


def same_binding(old, new):
    if fingerprint(old) != fingerprint(new):
        raise DemoError("stale_plan：技能、武器或DB依据已改变，保留既有结果并停止执行旧计划。", 409)
