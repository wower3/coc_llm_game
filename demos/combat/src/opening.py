"""One optional pre-round decision. Ordinary turns remain owned by Node."""
from typing import Literal
from pydantic import ConfigDict, model_validator
from . import names, weapons
from .contracts import Strict, Text, DemoError, alternatives, schema_for

class Assessment(Strict):
    model_config=ConfigDict(json_schema_extra=alternatives(
        ({"decision":{"enum":["normal","unnoticed"]},"statistic":{"type":"null"},"roller":{"type":"null"}},[]),
        ({"decision":{"const":"check"},"roller":{"const":"actor"},"statistic":{"const":"潜行"}},["roller","statistic"]),
        ({"decision":{"const":"check"},"roller":{"const":"target"},"statistic":{"enum":["侦查","聆听","心理学"]}},["roller","statistic"])))
    decision: Literal["normal", "check", "unnoticed"]
    roller: Literal["actor", "target"] | None = None
    statistic: Literal["侦查", "聆听", "心理学", "潜行"] | None = None
    benefit: Literal["bonus", "unless_fumble"] = "bonus"
    reason: Text

    @model_validator(mode="after")
    def direction(self):
        if self.decision == "check":
            allowed = {"actor": ("潜行",), "target": ("侦查", "聆听", "心理学")}
            if self.statistic not in allowed.get(self.roller, ()):
                raise ValueError("须指定检定方，actor 用潜行，target 用侦查、聆听或心理学。")
        elif self.statistic is not None or self.roller is not None:
            raise ValueError("只有 check 需要 roller 和 statistic。")
        return self

ASSESS = {"type":"function","function":{"name":"assess_opening",
    "description":"仅裁定当前轮前行动。已预料填 normal，明确未察觉填 unnoticed，有疑问填 check。优先让玩家检定。"
    "发起方 actor 用潜行，目标 target 用聆听、侦查或心理学。reason 只写已知迹象，保留尚未察觉的行动。"
    "benefit 只在未察觉时生效，争夺等战技默认 bonus，特殊近身开场可用 unless_fumble。",
    "parameters":schema_for(Assessment)}}

def finish(engine, s):
    """Unlock the first eligible regular turn without spending anyone's turn."""
    engine._sync(s, defer=True)
    s["flow"] = engine.flow.move(s["flow"], s["flow"]["ctx"]["currentPlayer"], "beginRounds")
    s.pop("prelude")

def verdict(engine, s, noticed, ref):
    pre = s["prelude"]
    if noticed:
        finish(engine, s)
        engine.event(s, ref, "对方已预判，按正常顺序进入第一轮。")
    else:
        pre["stage"] = "attempt"
        engine.event(s, ref, "对方未预判，先解决这一次开场行动，结果尚未确定。")

def assess(engine, sid, s, data, op):
    pre = s.get("prelude")
    if not pre or engine.decision(s)["kind"] != "assessment":
        raise DemoError("当前没有待裁定的开场。", 422)
    pre["benefit"] = data.benefit
    if data.decision != "check":
        verdict(engine,s,data.decision=="normal","notice_"+op)
        return
    who = pre[data.roller]
    opponent = pre["target" if data.roller=="actor" else "actor"]
    binding = engine._statistic(s, who, names.statistic(s,who,data.statistic))
    other = "侦查" if data.roller == "actor" else "潜行"
    opposition = engine._statistic(s, opponent, names.statistic(s,opponent,other))["target"]
    difficulty, divisor = ("extreme",5) if opposition>=90 else ("hard",2) if opposition>=50 else ("regular",1)
    positive = "目标已预判，按正常顺序行动。"
    negative = "目标未预判，先处理这一次开场行动。"
    if data.roller=="actor":
        positive, negative = negative, positive
    reason=data.reason
    if data.roller=="target" and who=="0":
        # The keeper's rationale can include facts that the investigator has
        # yet to notice. Only the prior public narration precedes this card.
        reason="判断你能否及时察觉周围的变化。"
        positive=f"你及时察觉到{s['actors'][opponent]['name']}试图{pre['action']}。"
    s["steps"].append(dict(id="notice_"+op,kind="general_check",opening_roller=data.roller,
        actor_ref=who, controller=s["actors"][who]["controller"],binding=binding,
        statistic=binding["statistic"],difficulty=difficulty,required_target=binding["target"]//divisor,
        target=binding["target"],net=0,modifiers=[],reason=reason,uses_action=False,
        success_description=positive,failure_description=negative))
    engine.drive(sid,s)

def stage_attempt(engine,s,ex):
    pre=s["prelude"]
    if (pre["stage"]!="attempt" or ex["attacker"]!=pre["actor"] or ex["defender"]!=pre["target"]
            or ex["kind"]!=pre["kind"]):
        raise DemoError("仅能承接当前开场的行动、发起人和对象。",422)
    if any((c["acting_ref"]==pre["actor"]) != (c["applies_to"]=="acting_character_check")
           for c in ex["circumstances"]):
        raise DemoError("本次没有对方的回应检定。",422)
    ex["unopposed"]=True
    ex["benefit"]="bonus" if ex["kind"]=="maneuver" else pre["benefit"]
    ex["response"]="unnoticed"
    s["exchange"]=ex
    engine._checks_plan(s,ex["id"])

def execute_attempt(engine,sid,s,step):
    ex=s["exchange"]
    a,d=ex["attacker"],ex["defender"]
    binding=step["checks"][a]
    engine._verify_binding(s,a,binding)
    roll=engine.store.once(sid,step["id"],step,lambda:engine._percentile(binding["target"],step["modifiers"][a]))
    won=roll["level"]!="fumble" and (ex["benefit"]=="unless_fumble" or roll["level"]!="failure")
    s["steps"].pop(0)
    label="战技" if ex["kind"]=="maneuver" else "近战"
    actor=s["actors"][a]["name"]
    engine.event(s,step["id"],f"{actor}的开场{label}掷出{roll['value']}，本次行动"+("成功。" if won else "未成功。"),
        [{**roll,"name":actor,"actor_ref":a,"label":"开场"+label,"skill_label":binding["skill_label"],"passed":won}])
    s["prelude"]["stage"]="outcome"
    s["prelude"]["success"]=won
    if won and ex["kind"]=="maneuver":
        engine._consequences(s,ex["on_success"],a,step["id"])
    elif won:
        plan=weapons.damage_plan(binding,roll["level"] in ("extreme","critical"))
        s["steps"].append(dict(id="damage_"+step["id"],kind="damage",actor_ref=a,target_ref=d,
            **plan,binding=binding,controller="player" if a=="0" and not plan["fixed"] else "director"))
    engine._settle(s)
