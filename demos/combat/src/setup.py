"""Isolated, immutable story handoff. No access to the main game's database."""
import json
import random
from pathlib import Path
from typing import Annotated, Literal
from pydantic import Field, model_validator
from . import names, weapons, effects
from .contracts import Reminder, Strict, Name, Text, DemoError, VERSION, schema_for
from .storage import fingerprint

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = {x["名称"]: x for x in json.loads((ROOT/"docs/NPC基础模板.json").read_text("utf8"))["模板"]}
Value = Annotated[int, Field(ge=1, le=100)]
Prose = Annotated[str, Field(min_length=1, max_length=16000)]
CORE = ("力量","体质","体型","敏捷","格斗（斗殴）","闪避","急救","攀爬","跳跃")
EXTRA = names.NOTICE_SKILLS

class Person(Strict):
    name: Name
    description: Text
    player: bool = False
    age: Annotated[int, Field(ge=15, le=89)] | None = None
    gender: Name | None = None
    values: dict[Name,Value] = {}
    hp: Annotated[int, Field(ge=0)] | None = None
    max_hp: Value | None = None
    major_wound: bool = False
    status: Literal["active","unconscious","dying","dead"] = "active"
    participating: bool = True
    equipment: list[Name] = []
    equipped: Name | None = None
    items: list[Name] = []

    @model_validator(mode="after")
    def validate_card(self):
        if self.player and (self.hp is None or any(k not in self.values for k in CORE[:6])):
            raise ValueError("玩家需要已有属性、斗殴、闪避和当前 HP。")
        if self.equipped and self.equipped not in self.equipment:
            raise ValueError("当前装备不在持有记录中。")
        if self.status!="active" and self.participating:
            raise ValueError("请先核对无法行动人物的参战资格。")
        if self.hp==0 and self.status=="active":
            raise ValueError("请核对零 HP 的实际状态。")
        return self

    def needs_template(self):
        return not self.player and any(k not in self.values for k in CORE)

class Story(Strict):
    location: Name
    scene_text: Prose
    facts: Prose
    reply: Prose
    player_message: Prose
    recent: list[Prose] = []
    reminders: list[Reminder] = []
    people: Annotated[list[Person],Field(min_length=2,max_length=12)]
    materials: dict[Name,Prose] = {}
    cited: list[Name] = []
    # A prior judgement, bound to the same pair, is authoritative.
    prior_notice: Literal["noticed","unnoticed"] | None = None
    prior_actor: Name | None = None
    prior_target: Name | None = None

    @model_validator(mode="after")
    def validate_packet(self):
        people={p.name for p in self.people}
        if len(people)!=len(self.people) or sum(p.player for p in self.people)!=1:
            raise ValueError("请提供唯一玩家及可区分的人物称谓。")
        if not set(self.cited)<=self.materials.keys():
            raise ValueError("获批引用不在材料目录中。")
        if self.prior_notice and (self.prior_actor not in people or self.prior_target not in people
                                  or self.prior_actor==self.prior_target):
            raise ValueError("已判定的开场需绑定双方。")
        return self

    def unread_materials(self):
        supplied = set(self.cited)
        return [name for name in self.materials if name not in supplied]


class Participant(Strict):
    name: Name
    side: Literal["pc","enemy"]
    goal: Text | None = Field(default=None, description=(
        "NPC 在当前冲突中的目标，结合身份、动机和局面确定。同伴也是 NPC。玩家控制的人物省略此项或填 null。"))
    template: Name | None = None

class Opening(Strict):
    actor: Name
    target: Name
    action: Text
    situation: Text
    kind: Literal["maneuver","melee"] = "maneuver"

class Setup(Strict):
    scene: Prose = Field(description=(
        "简述开场地点、环境与既有局面，用第三人称静态描述。玩家原话和已批准事实由程序另传，"
        "此处省略玩家动作、心理及接下来的剧情。"))
    participants: Annotated[list[Participant],Field(min_length=2,max_length=12)]
    skills: list[Name]
    equipment_types: list[Name]
    keeper_notes: Prose | None = Field(default=None, description=(
        "主持私有资料。对峙时只说明争执焦点和未决事项，省略假想的玩家行动。"))
    opening: Opening | None = None
    reminders: list[Reminder] = Field(default_factory=list,description=(
        "已明确轮次的约定逐条提交，kind 填 reminder。after_rounds 从第一轮起算，第三轮结束填 3。"
        "description 写条件及到时需核对的变化。已有交接提醒由程序保留，无新增则填空数组。"))

class Read(Strict):
    names: Annotated[list[Name],Field(min_length=1,max_length=12)]

TOOLS = tuple({"type":"function","function":{"name":name,"description":description,"parameters":schema_for(model)}}
    for name,model,description in (
        ("read_combat_setup_materials",Read,"仅按“可补读的剧本材料”中的名称，批量读取影响开场且尚缺的原文。"),
        ("submit_combat_setup",Setup,"提交开场场景和实际参与者。使用原称谓，调查员与同伴 side=pc，对方 enemy。仅标记缺值的人物填 template。"
         "skills 和 equipment_types 只填本场相关的规范名称。仅 NPC 填 goal，主持私有资料填 keeper_notes。明确的轮次约定填 reminders。"
         "通常 opening 为 null。突然且未结算的一项填 actor、target、action、situation，kind 争夺用 maneuver，普通近身交锋用 melee。")))

def warehouse(opening):
    player = Person(name="林岚",player=True,description="带着周衡交给自己的材料来到仓库。",hp=12,
        values=dict(zip(CORE,(55,60,60,65,55,40,35,40,40))), items=["账本"] if opening!="attack" else [])
    player.values.update({"侦查":60,"聆听":50,"心理学":35,"潜行":55})
    guard = Person(name="夜班看守",age=47,description="曾在仓库搬运，受托保管账本。",
        values={"侦查":40,"聆听":40,"心理学":30,"潜行":35},items=["账本"] if opening=="attack" else [])
    actor,target=(player,guard) if opening=="attack" else (guard,player)
    attempt = None
    if opening=="normal":
        text="林岚抱着账本与看守在卸货门前对峙，双方都已警觉。"
        message="我护住账本，留意看守的动静。"
    else:
        text=f"{target.name}转身望向门口，{actor.name}突然伸手去抢账本。争夺还没有结果。"
        message="我趁看守转身时去抢账本。" if opening=="attack" else "我抱着账本，转身看向门口。"
        attempt=Opening(actor=actor.name,target=target.name,action="争夺账本",situation=text)
    visible="你抱着账本，转头望向卸货门。院子里的脚步声忽然停了。" if opening=="defend" else text
    story=Story(location="旧仓库",scene_text="木箱沿墙堆叠，卸货门通向院子。",facts=text,reply=visible,
        player_message=message,people=[player,guard],materials={"夜班看守":"看守只想留下账本。"})
    plan=Setup(scene=text,participants=[Participant(name=player.name,side="pc"),
        Participant(name=guard.name,side="enemy",goal="留下账本",template="重体力劳动者")],
        skills=["侦查","潜行"],equipment_types=[],opening=attempt)
    return story,plan

def input_text(story,catalogue):
    people=[]
    for p in story.people:
        people.append(f"{p.name}｜{'玩家' if p.player else 'NPC'}｜{p.description}｜"
            f"{'需选模板' if p.needs_template() else '已有卡'}｜年龄 {p.age or '未说明'}｜性别 {p.gender or '未说明'}｜"
            f"{p.status}｜{'参战' if p.participating else '暂不参战'}｜持有 {'、'.join(p.items+p.equipment) or '无'}")
    sections=[
        ("模板",[n+"｜"+c["适用"] for n,c in TEMPLATES.items()]),
        ("技能名称",["、".join(sorted(set(names.SKILLS.values())|set(EXTRA)|{
            k for p in story.people for k in p.values if k not in names.ATTRIBUTES.values()}))]),
        ("装备类型",["、".join(x["name"] for x in catalogue.supported_types())]),
        ("当前场景",[story.location,story.scene_text]),("当前人物",people),
        ("已提供的剧本材料",[n+"｜"+story.materials[n] for n in dict.fromkeys(story.cited)]),
        ("可补读的剧本材料",story.unread_materials()),
        ("近期事实",story.recent),("玩家原话",[story.player_message]),("本轮已批准 F",[story.facts]),("本轮已发布 P",[story.reply])]
    if story.reminders:
        sections.append(("已登记的交接提醒",[r.model_dump_json() for r in story.reminders]))
    if story.prior_notice:
        sections.append(("已判定的开场",[f"{story.prior_actor} → {story.prior_target}，{story.prior_notice}"]))
    return "\n\n".join("【"+k+"】\n"+"\n".join(lines) for k,lines in sections if lines)

def generate(person,template,seed):
    if not person.needs_template():
        if template:
            raise DemoError("已有卡人物省略模板。",422)
        return dict(person.values)
    card=TEMPLATES.get(template)
    if not card or (card.get("性别") and person.gender not in (None,card["性别"])):
        raise DemoError(f"{person.name}需要符合人物资料的有效模板。",422)
    rng=random.Random(fingerprint([seed,person.name]))
    v={**card["属性"],**card["技能"]}
    training=v["闪避"]-v["敏捷"]//2
    for key in CORE[:4]:
        v[key]+=rng.randrange(9)-rng.randrange(9)
    age=person.age or 25
    pool=("力量","体型") if age<20 else ("力量","体质","敏捷")
    count=1 if age<20 else 0 if age<40 else 2**(age//10-4)
    offset=rng.randrange(len(pool))
    for i in range(count):
        v[pool[(offset+i)%len(pool)]]-=5
    v.update(person.values)
    if "闪避" not in person.values:
        v["闪避"]=max(1,v["敏捷"]//2+training)
    return {key:max(1,min(100,n)) for key,n in v.items()}

def build(engine,story,plan,mode,seed):
    people={p.name:p for p in story.people}
    player=next(p.name for p in story.people if p.player)
    entries=sorted(plan.participants,key=lambda x:x.name!=player)
    ids={entry.name:str(i) for i,entry in enumerate(entries)}
    if len(ids)!=len(entries) or not ids.keys()<=people.keys() or player not in ids:
        raise DemoError("人物须唯一且来自交接，至少包含玩家与对方。",422)
    if entries[0].side!="pc" or not any(entry.side=="enemy" for entry in entries):
        raise DemoError("玩家阵营为 pc，需有对方参与。",422)
    s=engine.empty(mode,"warehouse","story")
    s.update(title=story.location+" · 剧情交接",location=story.location,opening=story.reply,
        actors={},objects={},weapons={},history=[{"role":"keeper","text":story.reply}])
    labels={v:k for k,v in {**names.ATTRIBUTES,**names.SKILLS}.items()}|EXTRA
    for p in story.people:
        for k in p.values:
            labels.setdefault(k,"skill_"+fingerprint(k)[:16])
    order_skills={}
    core_skills={"闪避","格斗（斗殴）","急救"}
    for entry in entries:
        p=people[entry.name]
        ref=ids[p.name]
        v=generate(p,entry.template,seed)
        maximum=p.max_hp or (v["体质"]+v["体型"])//10
        hp=maximum if p.hp is None else p.hp
        if hp>maximum or maximum<1:
            raise DemoError("人物的本局生命记录需要核对。",422)
        a=s["actors"][ref]=dict(name=p.name,controller="player" if p.player else "director",
            side=entry.side,can_participate=p.participating,status=p.status,hp=hp,max_hp=maximum,
            major_wound=p.major_wound,revision=0,defenses=0,skills={},skill_labels={},weapon_ref="unarmed_"+ref)
        for k,n in v.items():
            key=labels[k]
            if key in names.ATTRIBUTES:
                a[key]=n
            else:
                a["skills"][key]=n
                a["skill_labels"][key]=k
        s["weapons"][a["weapon_ref"]]=weapons.make_item("unarmed",ref,catalogue=engine.catalogue)
        for i,k in enumerate(p.equipment):
            item_id=f"gear_{ref}_{i}"
            type_id=engine.catalogue.resolve_type(k)
            weapons.profile(type_id,engine.catalogue)
            s["weapons"][item_id]=weapons.make_item(type_id,ref,catalogue=engine.catalogue)
            if k==p.equipped:a["weapon_ref"]=item_id
        for i,k in enumerate(p.items):
            s["objects"][f"item_{ref}_{i}"]={"name":k,"holder":ref,"revision":0,"description":"","origin":"story"}
        binding=engine._weapon_binding(s,ref,a["weapon_ref"])
        order_skills[ref]=binding["target"]
        core_skills.add(binding["skill_label"])
    if not any(a["can_participate"] for a in s["actors"].values()):
        raise DemoError("没有可参与的角色。",422)
    s["setup"]={"prior_notice":None,"scene":plan.scene,"keeper_notes":plan.keeper_notes,
                "goals":{ids[p.name]:p.goal for p in entries if p.goal and not people[p.name].player},
                "initial_facts":story.facts,"initial_request":story.player_message}
    all_skills=set(names.catalogue(s)["skills"])
    if set(plan.skills)-all_skills:
        raise DemoError("所选技能尚无参战人物数据或目录定义，请核对技能名称。",422)
    gear=[engine.catalogue.resolve_type(n) for n in plan.equipment_types]
    gear.extend(x["profile_ref"] for x in s["weapons"].values() if x["profile_ref"]!="unarmed")
    chosen=[weapons.profile(k,engine.catalogue)["name"] for k in dict.fromkeys(gear)]
    s["setup"].update(skills=sorted(set(plan.skills)|core_skills),equipment_types=chosen)
    op=plan.opening
    if story.prior_notice and ((not op and story.prior_notice=="unnoticed") or
            (op and (op.actor,op.target)!=(story.prior_actor,story.prior_target))):
        raise DemoError("须承接已确认的开场双方。",422)
    if story.prior_notice:
        if not {story.prior_actor,story.prior_target}<=ids.keys():
            raise DemoError("须包含已判定的开场双方。",422)
        s["setup"]["prior_notice"]=story.prior_notice
    if op:
        if op.actor not in ids or op.target not in ids or op.actor==op.target:
            raise DemoError("请指定已列入本场的不同开场人物。",422)
        a,d=ids[op.actor],ids[op.target]
        if s["actors"][a]["side"]==s["actors"][d]["side"] or not all(s["actors"][k]["can_participate"] for k in (a,d)):
            raise DemoError("开场双方需参战且阵营不同。",422)
        if story.prior_notice!="noticed":
            s["prelude"]={**op.model_dump(),"actor":a,"target":d,"benefit":"bonus",
                "stage":"attempt" if story.prior_notice else "assess"}
    lots=list(ids.values())
    random.Random(fingerprint([seed,"initiative"])).shuffle(lots)
    s["flow"]=engine.flow.initial(s["actors"],opening="prelude" in s,skills=order_skills,
        lots={key:i for i,key in enumerate(lots)})
    engine._sync(s)
    # The prelude precedes round one. Use the same boundary clock as later reminders.
    seen=set()
    for note in [*story.reminders,*plan.reminders]:
        key=(names.normalized(note.description),note.after_rounds,note.interval_rounds,note.duration.model_dump_json())
        if key in seen:
            continue
        seen.add(key)
        effects.manage(s,"add",f"initial_{len(seen)}",note,"开场前已明确的轮次约定。","setup")
    return s
