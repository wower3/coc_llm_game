"""Opt-in live director and TCP checks, controlled percentile results, fresh sessions."""
import argparse
from hashlib import sha256
import json
from demos.combat.tests.live_native_api import Suite, ROOT, require
from demos.combat.tests.test_chg401_verdict import prepare, digits, NOTE

BASE=ROOT/"demos/combat"


def verify(s,a,b,response,win,*,natural=False,conflicting=False):
    c,sid,p=s.new(loadout="club")
    engine=s.combat.engine
    if natural:
        p,request=s.send(c,p,message="我决定用战技让对方失去平衡，愿意花掉这次主动行动。请先给我看确认卡。")
        s.ready(p)
        s.replay(c,"/api/action",request,p,sid)
        ex=s.state(sid)["exchange"]
        require(ex and ex["kind"]=="maneuver" and ex["response"],"missing exchange")
        response=ex["response"]
    else:
        version,state=s.combat.store.state(sid)
        prepare(engine,sid,state,response=response)
        state["history"].extend([{"role":"player","text":"我想让对方失去平衡。"},
            {"role":"keeper","text":"失衡仅在战技成功时产生。请确认掷骰。"+
              ("反击方在同等成功等级下占优。" if conflicting else "")}])
        s.combat.store.save(sid,version,state)
        p=c.get("/api/state").json()
    require(p["confirmation"] and p["confirmation"]["goal"] and "on_success" not in p["confirmation"] and not p["rolls"],"invalid public card or premature roll")
    require(not s.state(sid)["situations"],"premature situation")
    start=s.count()
    draws=list(digits(a,b))
    original=engine.randbelow
    def controlled(n):
        # Keep the counter case focused on the exchange rather than a new CON card.
        if not draws:return 0 if (a,b,response)==(79,31,"fight_back") else original(n)
        require(n==10,"unexpected die")
        return draws.pop(0)
    engine.randbelow=controlled
    try:
        q,request=s.confirm(c,p)
    finally:
        engine.randbelow=original
    s.ready(q)
    s.replay(c,"/api/confirm",request,q,sid)
    st=s.state(sid)
    require([r["value"] for r in st["rolls"][:2]]==[a,b],"fixture values changed")
    packet=json.loads((s.folder/f"request_{start+1:02}.json").read_text(encoding="utf8"))
    user=packet["messages"][1]["content"]
    require("on_success:" not in user and "程序裁定：" in user,"post-roll context")
    require(("战技成功" if win else "战技未生效") in user,"verdict not delivered")
    with s.combat.store.connection() as db:
        records=[json.loads(r[0]) for r in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%' ORDER BY rowid",(sid,))]
    handoff=next(r["current"] for r in records if r.get("status")=="continue" and r["current"]["pending_decision"].get("actor_ref")=="1")
    s.case["observed"]={"dice":[a,b],"response":response,"at_npc":len(handoff["active_situations"]),
        "all_notes":len(st["situations"]),"round":q["round"],"verdict":next(line for line in user.splitlines() if "程序裁定：" in line)}
    require(len(handoff["active_situations"])==int(win),"unexpected situation before NPC")
    if win:
        original=handoff["active_situations"][0]
        require(original["text"]==NOTE and "_consequence_" in original["source_ref"],
                "original effect missing or already changed before NPC")
    require(len(st["situations"])==int(win),"extra situation persisted")
    require(sum(k.endswith("_outcome") for k in st["events"])==int(win),"success consequence count")



cases={"both_failed":(79,70,"fight_back",False),"tie":(40,31,"fight_back",True),
       "dodge":(40,31,"dodge",False),"win":(32,70,"fight_back",True),
       "counter":(79,31,"fight_back",False),"natural":(79,70,None,False)}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=15831)
    parser.add_argument("--budget",type=int,required=True)
    parser.add_argument("cases",nargs="+",choices=cases)
    args=parser.parse_args()
    s=Suite(args.port,args.budget,task="CHG401",require_active_match=False)
    print(s.folder.name,flush=True)
    try:
        s.before={p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest()
                  for loc in ("src","prompts","fixtures","package.json","package-lock.json")
                  for p in ([BASE/loc] if (BASE/loc).is_file() else (BASE/loc).rglob("*"))
                  if p.is_file() and "__pycache__" not in p.parts}
        for name in args.cases:
            if s.transport_errors or s.count()>=s.budget:break
            s.run_case(name,lambda:verify(s,*cases[name],natural=name=="natural",conflicting=name=="both_failed"))
    finally:
        s.close()
        print(s.report["summary"],s.report["usage"],flush=True)
    if len(s.report["cases"])!=len(args.cases) or s.report["summary"]["failed"]:
        raise SystemExit(1)


if __name__=="__main__":
    main()
