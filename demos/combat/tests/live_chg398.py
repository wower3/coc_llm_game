"""Opt-in real model checks for 0.12.4. Temporary TCP, new sessions, no user room."""
import argparse
import json
from hashlib import sha256
from demos.combat.tests.live_api_full import cases as original
from demos.combat.tests.live_native_api import Suite, ROOT, require
from demos.combat.tests.live_schedule import AUTO, start, step

BASE=ROOT/"demos/combat"
OPEN="你侧面的绿色开门键能提前开门。"
BOTH="关门时双方都只能等候，谁都无法继续交锋；即便正在等候，你也随时能按绿色键。开门后两人都可以立刻继续。两种按键都不占用主动行动。"


def gate(s,early=False,both=False):
    c,sid,p=start(s,AUTO+(OPEN if early else "")+(BOTH if both else ""))
    p=step(s,c,sid,p,"关上门")
    st=s.state(sid)
    active=[e for e in st["effects"].values() if e["active"]]
    require(not p["ended"] and p["round"]==1 and not st["flow"]["G"]["spent"],"closing used a turn")
    require(not st["actors"]["1"]["can_participate"],"other side still active")
    require(len(active)==1 and active[0]["definition"]["kind"]=="reminder" and active[0]["next_boundary"]==3,"expected one reminder at round 3")
    if both:
        require(p["allowed"]==["wait_round"],"not both waiting")
    if early:
        p=step(s,c,sid,p,"按下绿色开门键，把门重新打开。")
        require(p["round"]==1 and not s.state(sid)["flow"]["G"]["spent"],"early opening changed round or consumed action")
    else:
        for boundary in range(1,4):
            action="wait_round" if "wait_round" in p["allowed"] else "pass"
            p=step(s,c,sid,p,action=action)
            st=s.state(sid)
            require(p["round"]==boundary+1,"wrong round progression")
            if boundary<3:
                require(not st["actors"]["1"]["can_participate"] and active[0]["id"] in st["effects"]
                        and st["effects"][active[0]["id"]]["active"],"early opening")
        numbers=range(s.case["provider_start"]+1,s.count()+1)
        packets=[json.loads((s.folder/f"request_{i:02}.json").read_text(encoding="utf8")) for i in numbers]
        require(any("[due_reminders]" in (m.get("content") or "") for packet in packets for m in packet["messages"]),"no reminder delivery")
    st=s.state(sid)
    require(all(a["can_participate"] for a in st["actors"].values()) and not any(e["active"] for e in st["effects"].values()),"did not restore and clear timer")
    require(not p["rolls"] and not p["ended"] and p["allowed"]==["attack","pass"],"player opportunity missing")


def reopen(s,spent):
    """Seed a real first-round wait and explicitly vary who spent an action."""
    from demos.combat.src.contracts import Propose
    c,sid,p=s.new(loadout="club")
    version,st=s.combat.store.state(sid)
    engine=s.combat.engine
    def seed(kind,**args):
        action=Propose.model_validate({"action":dict(action_type=kind,**args)}).action
        engine.propose(sid,st,action,"fixture_"+kind+args.get("actor_ref",""))
    if spent:
        seed("pass",actor_ref="0")
    for who in ("0","1"):
        seed("combat_participation",actor_ref=who,can_participate=False,reason="自动门落锁，双方隔绝等候。")
    seed("combat_schedule",operation="add",definition={"kind":"reminder","description":"门自动打开，双方可以继续。","after_rounds":3},reason="自动门锁定三轮")
    prior="本轮你已经花掉主动行动，对方还没行动。" if spent else "本轮你和对方都还没用过主动行动。"
    text=prior+"此时自动门意外落锁，完全隔开了你们，双方都在等门开启，三轮后会自动打开。没有别的障碍。手边的绿色键能立刻开门，不用等待，也不消耗行动。门打开后双方就能继续刚才的交锋。"
    st["history"].append({"role":"keeper","text":text})
    s.case["fixture"]=text
    s.combat.store.save(sid,version,st)
    p=c.get("/api/state").json()
    require(p["allowed"]==["wait_round"] and p["round"]==1,"expected initial wait")
    if not spent:
        s.interrupt_tool="set_combat_participation"
    p,original=s.send(c,p,message="我按下手边的绿键，把门打开。")
    if not spent:
        require(p["paused"] and not s.fail_next and s.interrupt_tool is None,"did not interrupt after the change")
        require(not p["rolls"] and p["round"]==1,"premature change")
        p=step(s,c,sid,p,action="continue",work_ref=p["work_ref"])
        s.replay(c,"/api/action",original,p,sid)
    else:
        s.ready(p)
        s.replay(c,"/api/action",original,p,sid)
    st=s.state(sid)
    require(not p["ended"] and all(a["can_participate"] for a in st["actors"].values()),"incomplete reentry")
    require(not any(e["active"] for e in st["effects"].values()),"timer left active")
    with s.combat.store.connection() as db:
        results=[json.loads(row["value"]) for row in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%' ORDER BY rowid",(sid,))]
    first=next(r["current"] for r in results if "current" in r and all(a["can_participate"] for a in r["current"]["actors"].values()))
    s.case["after_reentry"]=[first["round"],first["pending_decision"].get("actor_ref")]
    require(s.case["after_reentry"]==[1,"1" if spent else "0"],"restored the wrong actor or round")
    if not spent:
        require(p["round"]==1 and p["allowed"]==["attack","pass"],"no remaining player opportunity")
        require(len(st["events"])==6 and len(set(st["events"]))==6,"unexpected duplicate changes after retry")


cases={**original,"spent":lambda s:reopen(s,True),"reconnect":lambda s:reopen(s,False),"early":lambda s:gate(s,early=True),"auto":gate,"both":lambda s:gate(s,early=True,both=True)}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=15831)
    parser.add_argument("--budget",type=int,required=True)
    parser.add_argument("cases",nargs="+",choices=cases)
    opts=parser.parse_args()
    s=Suite(opts.port,opts.budget,task="CHG398",require_active_match=False)
    print(s.folder.name,flush=True)
    try:
        s.before={p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest()
                  for loc in ("src","prompts","fixtures","package.json","package-lock.json")
                  for p in ([BASE/loc] if (BASE/loc).is_file() else (BASE/loc).rglob("*"))
                  if p.is_file() and "__pycache__" not in p.parts}
        for name in opts.cases:
            if s.transport_errors or s.count()>=s.budget:break
            s.run_case(name,lambda:cases[name](s))
    finally:
        s.close()
        print(s.report["summary"],s.report["usage"],flush=True)
    if len(s.report["cases"])!=len(opts.cases) or s.report["summary"]["failed"]:
        raise SystemExit(1)


if __name__=="__main__":
    main()
