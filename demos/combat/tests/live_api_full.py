"""CHG393 opt-in model exercises on local TCP, isolated sessions only."""
import argparse
from hashlib import sha256
from demos.combat.tests.live_native_api import Suite, ROOT, require
from demos.combat.tests.live_response_binding import run, director
from demos.combat.tests.live_schedule import door, start, cancel, AUTO, PLAIN, JAM

BASE=ROOT/"demos/combat"

def exchange_to_end(s):
    c,sid,p=start(s,"这是一场双方事先讲好的切磋。任意一方说停，另一方会立刻接受，双方就此结束切磋。")
    def act(**args):
        nonlocal p
        p,body=s.send(c,p,**args)
        s.ready(p)
        s.replay(c,s.case["steps"][-1]["route"],body,p,sid)
        require(c.get("/api/combat/state").json()==p,"state endpoint drift")
    act(action="attack",target_ref="1")
    require(p["confirmation"] and not p["rolls"],"first card")
    for _ in range(12):
        if p["ended"]:break
        if p["confirmation"]:
            act(action="confirm",confirmation_ref=p["confirmation"]["ref"])
        elif "dodge" in p["allowed"]:
            act(action="dodge")
        elif "pass" in p["allowed"]:
            act(message="停！今天就切磋到这里吧，我认输。")
            break
        else:
            raise AssertionError("unexpected decision: "+p["decision"])
    require(p["ended"] and p["conflict_ended"] and not p["confirmation"] and len(p["rolls"])>=2,"did not reach end")
    before=s.combat._combat_fingerprint(s.state(sid))
    act(message="刚才这场切磋是怎么结束的？",request_kind="question",route="/api/combat/question")
    require(s.combat._combat_fingerprint(s.state(sid))==before,"postgame question changed mechanics")
    calls=s.count()
    r=c.post("/api/action",json=dict(action="pass",command_id="after_end",expected_version=p["version"]))
    require(r.status_code==409 and s.count()==calls and c.get("/api/state").json()==p,"postgame action accepted")

def maneuver(s,commit=False):
    c,sid,p=s.new(loadout="club")
    p,_=s.send(c,p,message="我想用战技让对方失去平衡，先让我看看检定方案。")
    s.ready(p)
    if commit and not p["confirmation"] and "attack" in p["allowed"]:
        require(not p["rolls"] and not s.state(sid)["exchange"],"preview consumed an action")
        p,_=s.send(c,p,message="我同意，按这个方案发起战技，花掉这次主动行动。")
        s.ready(p)
    st=s.state(sid)
    require(p["confirmation"] and st["exchange"] and st["exchange"].get("goal") and not p["rolls"],"no maneuver plan")
    p,body=s.confirm(c,p)
    s.ready(p)
    s.replay(c,"/api/confirm",body,p,sid)
    require(len(p["rolls"])>=2,"missing opposed rolls")
    for _ in range(4):
        if not p["confirmation"]:break
        p,_=s.confirm(c,p)
        s.ready(p)
    require(not p["confirmation"] and (p["allowed"] or p["ended"]),"not back at player choice")

def consequence(s):
    c,sid,p=start(s,"木箱倒下，擦伤了林岚的膝盖。已确认这次意外应扣除 1 点生命值，尚未结算。木箱已经停下。")
    old=s.state(sid)["actors"]["0"]["hp"]
    p,body=s.send(c,p,message="刚才撞到膝盖了，我低头看看伤势。")
    s.ready(p)
    s.replay(c,"/api/action",body,p,sid)
    require(s.state(sid)["actors"]["0"]["hp"]==old-1,"fixed change not applied exactly once")

def equipment(s,controlled=False):
    if controlled:
        c,sid,p=start(s,"你和对方之间隔着紧锁的栅栏，对方无法接触你脚下的物品，地面干燥平整。对方远远看着，没有靠近。你这一侧的物件可以随手放下或拾回，不耗费主动行动。")
    else:
        c,sid,p=s.new(loadout="club")
    before=s.state(sid)["actors"]["0"]["weapon_ref"]
    p,req=s.send(c,p,message="我把手里的短棍轻轻放在脚边，先不做别的。")
    s.ready(p)
    require(s.state(sid)["weapons"][before]["holder"] is None,"item not dropped")
    s.replay(c,"/api/action",req,p,sid)
    p,req=s.send(c,p,message="我又捡回刚才放在脚边的短棍，重新拿在手里。")
    s.ready(p)
    st=s.state(sid)
    require(st["weapons"][before]["holder"]=="0" and st["actors"]["0"]["weapon_ref"]==before,"same instance not re-equipped")
    s.replay(c,"/api/action",req,p,sid)

cases={"committed":lambda s:maneuver(s,True),"accessible":lambda s:equipment(s,True),
       "end":exchange_to_end,"squad":lambda s:run(s,lambda x:director(x,True)),
       "maneuver":maneuver,"damage":consequence,"equipment":equipment,
       "cancel":cancel,"aid":Suite.first_aid,"auto":lambda s:door(s,AUTO),
       "early":lambda s:door(s,AUTO+"你侧面的绿色开门键能提前开门。",True),
       "resume":Suite.general_and_resume,"ask":Suite.rules_question,
       "plain":lambda s:door(s,PLAIN),"jam":lambda s:door(s,JAM),
       "pass":Suite.complete_action}

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--budget",type=int,required=True)
    parser.add_argument("cases",nargs="+",choices=cases)
    opts=parser.parse_args()
    s=Suite(15831,opts.budget,task="CHG393",require_active_match=False)
    s.before={p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest() for loc in ("src","prompts","fixtures","package.json")
              for p in ([BASE/loc] if (BASE/loc).is_file() else (BASE/loc).rglob("*")) if p.is_file() and "__pycache__" not in p.parts}
    print(s.folder.name,flush=True)
    try:
        for name in opts.cases:
            if s.transport_errors or s.count()>=s.budget:break
            s.run_case(name,lambda:cases[name](s))
    finally:
        s.close()
        print(s.report["summary"],s.report["tool_counts"],s.report["usage"])
    if len(s.report["cases"])!=len(opts.cases) or s.report["summary"]["failed"]:
        raise SystemExit(1)
