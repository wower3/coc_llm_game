"""Canonical model-facing names; identifiers and numeric cards stay in the engine."""
import unicodedata
from .contracts import DemoError
from . import weapons

ATTRIBUTES = {"str":"力量","dex":"敏捷","con":"体质","siz":"体型","int":"智力",
              "pow":"意志","edu":"教育","app":"外貌","luck":"幸运"}
SKILLS = {**weapons.LABELS, "climb":"攀爬", "jump":"跳跃"}
NOTICE_SKILLS = {"侦查":"spot_hidden","聆听":"listen","心理学":"psychology","潜行":"stealth"}
ALIASES = {"斗殴":"brawl", "格斗（斧头）":"axe"}

def normalized(value):
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())

def skill_labels(state):
    labels = dict(SKILLS)
    if "setup" in state:
        labels.update({v:k for k,v in NOTICE_SKILLS.items()})
    for actor in state["actors"].values():
        for key, label in actor.get("skill_labels", {}).items():
            if key in labels and labels[key] != label:
                raise DemoError("invalid_skill_definition：同一技能键存在冲突名称。", 503)
            labels[key] = label
    return {key:label for key,label in labels.items()
            if "setup" in state or any(key in a["skills"] for a in state["actors"].values())}

def statistic(state, who, name):
    labels = {**ATTRIBUTES, **skill_labels(state)}
    needle = normalized(name)
    matches = {key for key,label in labels.items() if needle in
               (normalized(label), normalized(key))}
    matches.update(key for alias,key in ALIASES.items() if normalized(alias)==needle and key in labels)
    if len(matches) != 1:
        choices = [label for label in labels.values() if needle and needle in normalized(label)]
        prefix = "ambiguous_statistic" if len(matches)>1 or len(choices)>1 else "unknown_statistic"
        raise DemoError(prefix+"：请明确规范名称。可选："+ "、".join(choices or labels.values()),422)
    key = next(iter(matches))
    actor = state["actors"].get(who)
    if actor is None:
        raise DemoError("unknown_reference：行动者不存在。",422)
    value = actor.get(key) if key in ATTRIBUTES else actor["skills"].get(key)
    if type(value) is not int or not 1 <= value <= 100:
        raise DemoError("unsupported_statistic：该人物缺少"+labels[key]+"的实际数值（当前支持1—100），不能猜值或换技能。",422)
    return key

def catalogue(state):
    labels = skill_labels(state)
    return {"attributes":[label for key,label in ATTRIBUTES.items() if key!="luck"],
            "skills":sorted(set(labels.values())), "other_checks":["幸运"]}

def missing(state):
    groups = {}
    for ref,actor in state["actors"].items():
        absent = tuple(label for key,label in {**ATTRIBUTES,**skill_labels(state)}.items()
                       if type(actor.get(key) if key in ATTRIBUTES else actor["skills"].get(key)) is not int
                       or not 1 <= (actor.get(key) if key in ATTRIBUTES else actor["skills"].get(key)) <= 100)
        if absent:groups.setdefault(absent,[]).append(ref)
    return [{"actor_refs":refs,"names":list(absent)} for absent,refs in groups.items()]

def item_name(item, catalogue):
    return item.get("name") or (catalogue.record(item["profile_ref"])["name"] if item.get("profile_ref") else "未命名物件")

def item_labels(state, catalogue, who=None, ground=False, weapons_only=False):
    pool = dict(state["weapons"])
    if not weapons_only:pool.update(state["objects"])
    pool = {ref:item for ref,item in pool.items() if not item.get("removed") and
            (item.get("holder") is None if ground else item.get("holder")==who)}
    labels = {ref:("徒手" if item.get("profile_ref")=="unarmed" else item_name(item,catalogue))
              for ref,item in pool.items()}
    counts = {}
    for label in labels.values():counts[label]=counts.get(label,0)+1
    original=dict(labels)
    for ref,label in original.items():
        if counts[label]>1:
            if not ground and state["actors"][who]["weapon_ref"]==ref:
                labels[ref]="当前使用的"+label
            else:
                peers=sorted(r for r,v in original.items() if v==label and
                             (ground or r!=state["actors"][who]["weapon_ref"]))
                labels[ref]=label+"（第"+str(peers.index(ref)+1)+"件）"
    return labels

def resolve_holder_item(state, catalogue, selection):
    """Find an existing instance across inventories, including unheld items."""
    owners = [*state["actors"], None]
    if "from_holder" in selection.model_fields_set:
        if selection.from_holder not in owners:
            raise DemoError("unknown_reference：原持有人不存在。", 422)
        owners = [selection.from_holder]
    pool = {**state["weapons"], **state["objects"]}
    needle = normalized(selection.item_name)
    matches = []
    for owner in owners:
        for ref, label in item_labels(state, catalogue, owner, ground=owner is None).items():
            if needle in (normalized(label), normalized(item_name(pool[ref], catalogue))):
                matches.append(ref)
    if not matches:
        raise DemoError("unknown_item：请核对已登记的物品名称及原持有人。", 422)
    if len(matches) > 1:
        raise DemoError("ambiguous_item：请用 from_holder 指定原持有人，并使用完整物品标签。", 422)
    return matches[0]


def resolve_item(state, catalogue, who, name, operation):
    if who not in state["actors"]:raise DemoError("unknown_reference：行动者不存在。",422)
    only_weapons = operation in ("attack","fight_back","equip_weapon","drop_weapon")
    labels = item_labels(state,catalogue,who)
    if only_weapons:labels={ref:label for ref,label in labels.items() if ref in state["weapons"]}
    pool = {**state["weapons"], **state["objects"]}
    needle=normalized(name)
    exact=[ref for ref,label in labels.items() if normalized(label)==needle]
    # A plain duplicated name must remain ambiguous even if one generated label differs.
    plain=[ref for ref in labels if normalized(item_name(pool[ref],catalogue))==needle]
    matches=plain if len(plain)>1 else exact or plain
    if not matches and needle in ("徒手","拳头") and only_weapons:
        matches=[ref for ref in labels if pool[ref].get("profile_ref")=="unarmed"]
    if len(matches)!=1:
        raise DemoError(("ambiguous_item" if matches else "unknown_item")+
                        "：请按人物和装备名称明确选择。当前可选："+("、".join(labels.values()) or "无"),422)
    return matches[0]
