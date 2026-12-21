"""Durable independent setup conversation. Only submitted game data crosses over."""
from uuid import uuid4
import json
from pydantic import ValidationError
from .contracts import Command, VERSION, DemoError, MAX_CALLS
from . import setup
from .storage import packed

def create(combat,story,mode,plan=None):
    if mode=="model" and not combat.agent.available:
        raise DemoError("当前未配置模型。",503)
    if mode=="rules" and not plan:
        raise DemoError("规则模式需要演练预设。",422)
    work=dict(id=uuid4().hex,receipt_ids=[],iteration=0,segment=0,status="running",
        request_kind="setup",unread_materials=story.unread_materials(),profile=combat.agent.profile,messages=[
            {"role":"system","content":(setup.ROOT/"prompts/loader.md").read_text(encoding="utf8")},
            {"role":"user","content":setup.input_text(story,combat.catalogue)}])
    s={"protocol":VERSION,"profile":combat.agent.profile,"mode":mode,"loading":story.model_dump(),
       "seed":uuid4().hex,"work":work,"preset":plan.model_dump() if mode=="rules" else None}
    sid,token=combat.store.create(s)
    combat._run(sid,0,s)
    return sid,token

def public(combat,sid,version,s):
    w=s["work"]
    return dict(protocol=VERSION,version=version,title="战斗场景准备",location=s["loading"]["location"],
        scenario="warehouse",mode=s["mode"],loading=True,round=0,actors=[],history=[],rolls=[],
        allowed=[],confirmation=None,decision="正在整理场景",paused=True,work_ref=w["id"],
        pause_reason=w.get("pause_reason") or "上次准备尚未完成，可继续。",active_request_kind="setup",
        can_question=False,model_calls=combat.store.calls(sid),segment_limit=MAX_CALLS)

def step(combat,sid,s):
    story=setup.Story.model_validate(s["loading"])
    w=s["work"]
    if s["mode"]=="rules":
        return setup.build(combat.engine,story,setup.Setup.model_validate(s["preset"]),"rules",s["seed"])
    answer=combat.agent.respond(sid,w)
    calls=answer.get("tool_calls") or []
    w["messages"].append(answer)
    w["iteration"]+=1
    if not calls:
        w["messages"].append({"role":"user","content":"请通过 submit_combat_setup 提交。"})
    for call in calls:
        fn=call["function"]
        try:
            args=json.loads(fn["arguments"])
            if fn["name"]=="read_combat_setup_materials":
                # Update availability in the same saved work as the tool reply.
                # Repeated, batched or stale calls must not inject a second copy.
                remaining = w["unread_materials"]
                result = {}
                for name in dict.fromkeys(setup.Read.model_validate(args).names):
                    if name in remaining:
                        result[name] = story.materials[name]
                        remaining.remove(name)
                    elif name in story.materials:
                        result[name] = "已提供全文，请使用前文。"
                    else:
                        result[name] = "未找到该材料，请核对可补读目录。"
            elif fn["name"]=="submit_combat_setup":
                if len(calls)!=1:
                    raise DemoError("请读完返回材料后单独提交。",422)
                return setup.build(combat.engine,story,setup.Setup.model_validate(args),"model",s["seed"])
            else:
                raise DemoError("请使用本次加载工具。",422)
        except ValidationError as err:
            result={"errors":[[e["loc"],e["msg"]] for e in err.errors(include_input=False)]}
        except DemoError as err:
            if err.status>=500:raise
            result={"rejected":err.message}
        except ValueError:
            result={"rejected":"请填写有效参数。"}
        w["messages"].append({"role":"tool","tool_call_id":call["id"],"content":packed(result)})
    return None

def ready(combat,sid,s,loaded,version):
    # Only the public reply goes to the public history. Preserve the original
    # intent without handing a new regular player turn to the model.
    loaded["profile"]=combat.agent.profile
    ids=s["work"]["receipt_ids"]
    if combat.engine.decision(loaded)["controller"]=="player":
        return combat._complete(sid,version,loaded,ids)
    cmd=Command(command_id="start_"+uuid4().hex,expected_version=version,action="message",
                message=s["loading"]["player_message"][:2000])
    loaded["work"]=combat._work(loaded,cmd,sid=sid)
    loaded["work"]["receipt_ids"]=ids
    return None
