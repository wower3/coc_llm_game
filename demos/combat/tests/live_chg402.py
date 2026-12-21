"""Opt-in CHG402 player-driven live games with ordinary dice and isolated HTTP sessions."""
from pathlib import Path
import argparse, json, time
from hashlib import sha256
from demos.combat.tests.live_native_api import Suite, ROOT, require
from demos.combat.src.contracts import DemoError

BASE = ROOT / "demos/combat"
OPEN = {
    "duel": "我冲他喊「我只想从这条巷子过去！」脚下踩过积水，借溅起的水花晃他一下，趁机用战技让他失去平衡，好给自己让出路。这就是我这轮的行动。",
    "squad": "我朝周衡、沈宁喊「都别落单！两轮后咱们再看谁需要接应！」我借货箱边上散落的包装杂物做个假动作，试着用战技让领头的拦路者失去平衡。我要给同伴争取时间，这轮就做这个。"
}

def sources():
    return {p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest()
            for loc in ("src","prompts","fixtures","package.json","package-lock.json")
            for p in ([BASE/loc] if (BASE/loc).is_file() else (BASE/loc).rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}

def comparable(p):
    return {**p,"situations":sorted(p["situations"],key=lambda v:v["id"])}


def resume_test(s,scenario,folder):
    # Only resume a closed, isolated CHG402 run that stopped on an order-only mismatch.
    import sqlite3, secrets, httpx, shutil
    from demos.combat.src.app import COOKIE_NAME
    require(Path(folder).name==folder and folder.startswith("CHG402_"+scenario+"_api_"),"not a CHG402 folder")
    source=s.folder.parent/folder
    require(source.resolve().parent==s.folder.parent.resolve(),"unexpected test directory")
    d=json.loads((source/"summary.json").read_text(encoding="utf8"))
    old=d["cases"][0]
    require(d["temporary_server_closed"] and d["profile"]==s.report["profile"] and
            old["error"]=="receipt and state differ","unexpected checkpoint")
    sid=old["sessions"][0]
    require(len(old["sessions"])==1 and old["name"]==scenario,"wrong test")
    with sqlite3.connect((source/"api.sqlite3").as_uri()+"?mode=ro",uri=True) as db, s.combat.store.connection() as dest:
        db.backup(dest)
        token=secrets.token_urlsafe(32)
        dest.execute("UPDATE sessions SET token=? WHERE id=?",(sha256(token.encode()).hexdigest(),sid))
    c=httpx.Client(base_url=s.origin,trust_env=False,timeout=httpx.Timeout(900,connect=3))
    s.clients.append(c)
    c.cookies.set(COOKIE_NAME,token)
    p=c.get("/api/state").json()
    require(comparable(old["steps"][-1]["response"])==comparable(p),"non-order state difference")
    for f in source.glob("request_*.json"):shutil.copy2(f,s.folder/f.name)
    s.report["provider_requests"]=d["provider_requests"]
    s.case.update({k:old[k] for k in ("sessions","steps","start","events","checkpoints")})
    s.case["resume_from"]=folder
    s.case["reordered"]=[len(old["steps"])]
    s.flush()
    return c,sid,p

def game(s, scenario, folder):
    if folder:
        c,sid,p=resume_test(s,scenario,folder)
    else:
        c,sid,p=s.new(scenario=scenario,loadout="club")
        require(s.state(sid)["mode"]=="model" and not p["rolls"],"expected untouched model game")
        s.case["start"]=p
        s.case["checkpoints"]=[]
    def save():
        state=s.state(sid)
        a={i:[v["name"],v["hp"],v["status"],v["can_participate"]] for i,v in state["actors"].items()}
        snapshot=dict(round=p["round"],version=p["version"],rolls=len(p["rolls"]),actors=a,
                      events=[state["results"][r]["text"] for r in state["events"][len(s.case.get("events",[])):]],
                      schedules=list(state.get("schedules",{})),calls=s.count())
        s.case["events"]=list(state["events"])
        s.case["checkpoints"].append(snapshot)
        s.flush()
    if not folder:save()
    manual=sum(step["request"]["action"] not in ("confirm","continue") for step in s.case.get("steps",[]))
    previous=False
    while not p["ended"]:
        require(s.count()<s.budget,"provider budget exhausted")
        if p.get("paused") and not previous and s.transport_errors<=1:
            previous=True
            time.sleep(2)
            q,req=s.send(c,p,action="continue",work_ref=p["work_ref"])
        elif p.get("confirmation") and not p.get("paused"):
            previous=False
            q,req=s.confirm(c,p)
        else:
            if manual==0:
                line=OPEN[scenario]
            else:
                prompt=s.folder/f"choice_{manual}.txt"
                s.case["waiting"]=manual
                s.flush()
                deadline=time.monotonic()+1500
                while not prompt.exists():
                    if time.monotonic()>deadline:raise TimeoutError("no player choice")
                    time.sleep(.4)
                line=prompt.read_text(encoding="utf-8-sig").strip()
                del s.case["waiting"]
            manual+=1
            previous=False
            if line=="/stop":raise RuntimeError("operator stopped")
            if line=="/continue":q,req=s.send(c,p,action="continue",work_ref=p["work_ref"])
            elif line.startswith("/"):q,req=s.send(c,p,action=line[1:])
            else:q,req=s.send(c,p,message=line)
        p=q
        save()
        reread=c.get("/api/state").json()
        if reread!=p:
            require(comparable(reread)==comparable(p),"non-order state difference")
            s.case.setdefault("reordered",[]).append(len(s.case["steps"]))
    require(p["conflict_ended"] and not p["allowed"] and not p["confirmation"] and not p["paused"] and p["rolls"],"incomplete end")
    before=s.count()
    s.replay(c,s.case["steps"][-1]["route"],req,p,sid)
    denial=c.post("/api/action",json={"command_id":"after_end","expected_version":p["version"],"action":"pass"})
    s.case["end_checks"]={"post_end":denial.status_code,"replay":True,"unchanged":comparable(c.get("/api/state").json())==comparable(p) and before==s.count()}
    require(denial.status_code==409 and s.case["end_checks"]["unchanged"],"end lock failed")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("scenario",choices=OPEN)
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--budget",type=int,required=True)
    parser.add_argument("--resume")
    args=parser.parse_args()
    for i in range(6):
        try:
            s=Suite(args.port,args.budget,task="CHG402_"+args.scenario,require_active_match=False)
            break
        except DemoError as e:
            if "资料库暂不可用" not in str(e) or i==5:raise
            time.sleep(3)
    print(s.folder.name,flush=True)
    try:
        s.before=sources()
        s.run_case(args.scenario,lambda:game(s,args.scenario,args.resume))
    finally:
        s.close()
    if s.report["summary"]["failed"]:raise SystemExit(1)
if __name__=="__main__":main()
