"""One independent JSON request. All input comes from the frozen, approved room handoff."""
from typing import Annotated, Literal
from pydantic import Field
from demos.combat.src import setup
from demos.combat.src.contracts import DemoError, Text
from .combat_cards import LABELS, combat_values

PROMPT = """你负责将已批准并保存的剧情转为战斗初始化配置。材料是游戏资料。以本轮事实、实判和当前状态为准，保持身份与线索披露边界。已结算的攻击、伤害不再执行。保留玩家尚未作出的选择。
只列实际参战者。优先沿用已有称谓。现场允许时，可补充确实介入的普通临时 NPC，在 new_npc 写一句身份及介入依据。若在场人员已经明确，遵循原文。不得虚构开战理由或关键人物。
只输出 JSON 对象，格式如下，尖括号按实际替换，数组按需填写。
{"scene":"<第三人称环境和局面>","participants":[{"name":"<称谓>","side":"<pc 或 enemy>","goal":null,"template":null,"new_npc":null}],"skills":["<技能名>"],"equipment_types":["<装备类型>"],"keeper_notes":null,"opening":null,"prior_notice":null,"reminders":[]}
调查员与同伴为 pc，对方为 enemy。NPC 需填 goal。需选模板的人物及新人只填模板目录中「｜」左侧的名称，已有卡填 null。技能和装备类型只选目录中相关名称。目录不代表已持有。主持私有信息放在 keeper_notes。具体数值留在程序。
只有明确约定轮次时才填写 reminders，格式为 [{"kind":"reminder","after_rounds":3,"description":"到时核对的事项"}]，否则填 []。
prior_notice 默认为 null。仅当本轮或近期已批准事实明确记载同一次袭击的察觉结论时，填 {"actor":"袭击者称谓","target":"受袭者称谓","result":"noticed 或 unnoticed","quote":"逐字摘录含双方称谓及察觉结论的事实"}。背对、没写反应或剧本设定都不能代替已作出的判断。已判察觉用 noticed，已判未察觉用 unnoticed。
opening 仅用于首轮前尚未结算的突然袭击。填写 actor、target（名单中的称谓）、action、situation、kind（melee 或 maneuver）。察觉待判时仅描述可观察事实，所有字段均保留察觉与命中的悬念。"""
CHECK = "提交前核对 opening。背后突袭且察觉待判或已判未察觉，必须填写这次未结算的动作。已互见、已察觉、正面对峙后的抢攻或已结算填 null。"


class Participant(setup.Participant):
    new_npc: Text | None = None


class PriorNotice(setup.Strict):
    actor: setup.Name
    target: setup.Name
    result: Literal["noticed", "unnoticed"]
    quote: setup.Prose


class Plan(setup.Setup):
    prior_notice: PriorNotice | None = None
    participants: Annotated[list[Participant], Field(min_length=2, max_length=12)]


class Packet(setup.Story):
    # The entrance roster includes bystanders and can be empty except for the player.
    people: Annotated[list[setup.Person], Field(min_length=1)]


def person(source, catalogue):
    data = source["value"]
    player = source["kind"] == "character"
    sheet = data["sheet"] if player else data["variables"]
    if player:
        values = {LABELS.get(key, key): n for key, n in
                  {**sheet["attributes"], **sheet["skills"]}.items()
                  if type(n) is int and 0 < n <= 100}
        hp, maximum = sheet["vitals"]["hit_points"], source.get("max_hp")
    else:
        values, hp, maximum = combat_values(sheet)
    conditions = data.get("conditions", [])
    status = next((s for label, s in (("死亡", "dead"), ("濒死", "dying"), ("昏迷", "unconscious"))
                   if label in conditions), "active")
    if not player and status == "active":
        status = sheet.get("status", "active")
    gear, items = [], []
    supported = {p["profile_ref"]:p["name"] for p in catalogue.supported_types()}
    for item in source["items"]:
        try:
            weapon = supported.get(catalogue.resolve_type(item))
        except DemoError:
            weapon = None
        if weapon:
            gear.append(weapon)
        else:
            items.append(item)
    desc = "调查员" if player else sheet.get("description", "现场人物")
    return setup.Person(name=sheet["name"] if player else data["name"], player=player,
        values=values, description="，".join([desc, *conditions])[:500],
        hp=hp, max_hp=maximum, status=status, participating=status=="active",
        major_wound="重伤" in conditions, age=sheet.get("age"), gender=sheet.get("gender"),
        equipment=gear, items=items, equipped=sheet.get("equipped"))


def packet(request, catalogue):
    ctx = request["context"]
    people = [person(p, catalogue) for p in request["people"]]
    # Keep the first occurrence of each supplied passage. Never expand a directory.
    texts = list(dict.fromkeys(ctx["first"].values()))
    parts = list(texts)
    for item in ctx["extra"]:
        text = item["text"]
        for previous in sorted(parts, key=len, reverse=True):
            if text == previous:
                text = ""
                break
            if previous and text.startswith(previous + "\n\n"):
                text = text[len(previous)+2:]
            elif previous and text.endswith("\n\n" + previous):
                text = text[:-len(previous)-2]
            elif previous:
                text = text.replace("\n\n" + previous + "\n\n", "\n\n")
        if text.strip():
            parts.append(text.strip())
    materials = {}
    first = parts[0] if parts else ctx["location"]
    for text in [first[16000:], *parts[1:]]:
        for offset in range(0, len(text), 16000):
            materials[f"原文{len(materials)+1}"] = text[offset:offset+16000]
    return Packet(location=ctx["location"], scene_text=first[:16000], people=people,
        materials=materials, cited=list(materials), recent=ctx["recent"],
        player_message=request["message"], facts=request["facts"], reply=request["reply"])


def messages(story, catalogue):
    return [{"role":"system", "content":PROMPT},
            {"role":"user", "content":setup.input_text(story, catalogue)+"\n\n"+CHECK}]


def build(engine, request, story, plan):
    roster = {p.name:p for p in story.people}
    identities = {p.name:[source["kind"], source["actor"]]
                  for p, source in zip(story.people, request["people"], strict=True)}
    chosen = []
    for entry in plan.participants:
        if entry.new_npc:
            if entry.name in roster:
                raise DemoError("已登记人物不能作为新人提交。", 422)
            roster[entry.name] = setup.Person(name=entry.name, description=entry.new_npc)
            identities[entry.name] = ["temporary", request["id"]+"-"+str(len(chosen))]
        if entry.name not in roster:
            raise DemoError("请沿用人物名单称谓，普通临时人物需填写 new_npc。", 422)
        chosen.append(roster[entry.name])
    if not any(p.player for p in chosen):
        raise DemoError("参战者中缺少调查员。", 422)
    source = {**story.model_dump(), "people":chosen}
    if prior := plan.prior_notice:
        if (not prior.quote.strip() or prior.actor not in prior.quote or prior.target not in prior.quote
                or not any(prior.quote in fact for fact in [story.facts, *story.recent])):
            raise DemoError("已判察觉须来自明确记录双方的同一条已批准事实。", 422)
        source.update(prior_notice=prior.result, prior_actor=prior.actor, prior_target=prior.target)
    selected = setup.Story.model_validate(source)
    state = setup.build(engine, selected, plan, "model", request["id"])
    bindings = {k:identities[a["name"]] for k,a in state["actors"].items()}
    return state, bindings
