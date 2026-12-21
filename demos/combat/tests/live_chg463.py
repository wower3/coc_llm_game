"""CHG463. Four isolated end-to-end API encounters. Only --live contacts the model.
At each decision write {"message":"..."} to <case>/next.json (or {"action":"continue"}).
The client retains its own cookie in memory. Only dice confirmations are automatic.
"""
from pathlib import Path
import argparse,json,time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from demos.combat.src import setup,weapons
from demos.combat.src.app import create_app,COOKIE_NAME
from demos.combat.src.contracts import VERSION
from demos.combat.tests.live_chg461 import snapshot

ROOT=Path(__file__).resolve().parents[1]/"results/local/CHG463"
def person(name,dex,description,items=None,skill=55):
    return setup.Person(name=name,player=name=="林岚",description=description,items=items or [],
        hp=16,max_hp=16,values={**dict(zip(setup.CORE,[55,65,55,dex,skill,50,45,60,55])),
        "侦查":60,"聆听":55,"潜行":55,"心理学":40})

def story(code):
    pc=person("林岚",80,"调查员，习惯先开口交涉。",skill=70)
    ally=person("周衡",61,"林岚的同伴，擅长与同伴配合。")
    if code=="A":
        return setup.Story(location="旧仓库",scene_text="交接桌旁堆着木箱，旧仓库只剩两个人。账本原件明早交给审计员。",
            people=[pc,person("夜班看守",52,"受托保管账本。只想拿回原件。",["账本"],60)],
            facts="看守背对林岚看着窗外，手里捏着账本。林岚突然伸手去夺，看守没有察觉，争夺尚未结算。看守会试着夺回账本，但双方都只争保管权。如果林岚主动认输并让他收好账本，他就停止争夺。",
            reply="守夜人背着你，捏着那本账，没见你伸手。",player_message="我伸手去拿他手里的账本。",
            prior_actor="林岚",prior_target="夜班看守",prior_notice="unnoticed")
    if code=="B":
        return setup.Story(location="蓝鲸酒馆",scene_text="打烊后的酒馆，吧台外侧有一摞干净的厚桌布和几只软垫。侍者刚把桌上的杯子收走。",
            people=[pc,ally,person("邱姐",65,"另一队的队长，想抢下红绸。"),person("小叶",47,"邱姐的搭档，负责牵制对手。")],
            facts="酒馆里两队为决定今晚谁洗碗，约好玩抢红绸。林岚和周衡一队，邱姐和小叶一队。红绸正放在吧台中央，双方同时起步，都看到了对方。只能拉扯和阻挡，不能伤人。拿着红绸带到自己一侧的长凳才赢，认输也可结束。还没人碰到红绸。",
            reply="哨声一响，四个人同时向吧台靠过去，红绸就在中间。",player_message="我看看吧台边能用的东西，准备和周衡配合。")
    if code=="C":
        return setup.Story(location="车站行李厅",scene_text="停运车站里，一道旧式分拣门把值班间与行李厅分开，门关上后里面的人要花时间开门。厅边有长凳，出口通向站台。",
            people=[pc,ally,person("沈宁",70,"与林岚同行，保管车票，打算先带票上站台。",["车票"]),
                    person("领队",68,"追赶者的领队，想留下车票，票交给他就会叫停。"),
                    person("阿洛",55,"追赶者，准备挡住周衡。"),person("小田",48,"追赶者，刚进值班间抄近路。")],
            facts="林岚、周衡、沈宁和领队、阿洛、小田正为了唯一的末班车票推搡争抢，双方已经看清彼此，尚未分出结果。车票在沈宁手里。小田在值班间内，门开着，林岚就在门外。两队都不想伤人。只要有一方认输让出车票，对方就停止争抢。",
            reply="周衡朝你使了个眼色。沈宁攥着车票，小田刚从你身边钻进值班间，门还开着。",player_message="我和周衡、沈宁一起护着那张票，看看能不能把追来的人分开。")
    return setup.Story(location="渡口候船室",scene_text="只有一扇自动闸门通往渡船。闸门前有一条黄线，玻璃窗外是栈桥。绿色灯亮时，过线的人就能上船。",
        people=[pc,person("码头巡查员",57,"受托拦住林岚问话，不能越过黄线追上船。")],
        facts="林岚和巡查员在闸门内侧相互拉扯，双方都看见对方了。巡查员想把林岚带回办公室，林岚持有有效登船许可。广播已明确闸门在第三轮结束时自动开启，第一轮还没开始。开门时若林岚还在门边，就可以直接穿过黄线。巡查员不能追上船，若林岚放弃登船或登上船，冲突结束。",
        reply="广播响起，三轮后开闸。巡查员在黄线旁拦住了你，闸门上的灯还是红的。",player_message="我要赶上船。我留在闸门边等绿灯，先不往办公室去。")

def dump(p,x):
    t=p.with_suffix(".tmp")
    t.write_text(json.dumps(x,ensure_ascii=False,indent=1),"utf8")
    for attempt in range(30):
        try:
            t.replace(p)
            return
        except PermissionError:
            time.sleep(.1)
    t.replace(p)

def wait_input(folder,rec):
    rec["status"]="waiting"
    dump(folder/"test.json",rec)
    incoming=folder/"next.json"
    start=time.monotonic()
    while not incoming.exists():
        time.sleep(.4)
        if time.monotonic()-start>1200:
            rec["status"]="idle"
            dump(folder/"test.json",rec)
            return None
    payload=json.loads(incoming.read_text("utf8"))
    incoming.rename(folder/("input_"+str(len(rec["steps"]))+".json"))
    if "message" in payload:payload["action"]="message"
    return payload

def run(directory,code,*,resume_copy=False):
    folder=directory/code
    folder.mkdir(exist_ok=resume_copy)
    packet=story(code)
    database=folder/"trace.db"
    if resume_copy:
        import sqlite3,secrets,hashlib
        # Continue a synthetic fixture on a separate copy. Preserve all game state and receipts.
        target=folder/"resume.db"
        assert not target.exists() and directory.parent.resolve()==ROOT.resolve()
        token=secrets.token_urlsafe(32)
        with sqlite3.connect(database.resolve().as_uri()+"?mode=ro",uri=True) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
            assert dst.execute("update sessions set token=?",(hashlib.sha256(token.encode()).hexdigest(),)).rowcount==1
        database=target
    app=create_app(database,catalogue=weapons._catalogue())
    game=app.state.combat
    agent=game.agent
    send=agent.respond
    rec=dict(code=code,version=VERSION,packet=packet.model_dump(),calls=[],steps=[],status="starting")
    if resume_copy:
        rec=json.loads((folder/"interrupted.json").read_text("utf8"))
        assert rec["status"]=="waiting" and rec["version"]==VERSION and rec["code"]==code
        rec["resumed_after"]=len(rec["steps"])
    def save():dump(folder/"test.json",rec)
    def instrument(sid,work):
        state=game.store.state(sid)[1]
        d={"index":len(rec["calls"])+1,"step":len(rec["steps"]),"stage":work["request_kind"],
            "slot":f"{work['id']}_{work['iteration']}","before":snapshot(game,state)}
        rec["calls"].append(d)
        start=time.monotonic()
        save()
        try:
            a=send(sid,work)
            diag=getattr(agent.model,"last_transport_diagnostics",{}) or {}
            d["hit"]=diag.get("prompt_cache_hit_tokens")
            d["miss"]=diag.get("prompt_cache_miss_tokens")
            d["ops"]=[{"name":o["function"]["name"],"args":json.loads(o['function']['arguments']),"id":o["id"]} for o in a.get("tool_calls",[])]
            return a
        except Exception as ex:
            d["error"]=type(ex).__name__
            raise
        finally:
            d["seconds"]=round(time.monotonic()-start,2)
            save()
    agent.respond=instrument
    v=None
    save()
    with TestClient(app) as client:
        action="story"
        payload=packet.model_dump()
        if resume_copy:
            client.cookies.set(COOKIE_NAME,token,domain="testserver.local",path="/")
            v=client.get("/api/state").json()
            last=rec["steps"][-1]["view"]
            assert all(v[k]==last[k] for k in ("version","history","rolls","model_calls","actors","objects","round"))
            payload=wait_input(folder,rec)
            if not payload:return
            action=payload["action"]
            payload.update(expected_version=v["version"],command_id="step_"+str(len(rec["steps"])))
        while True:
            rec["status"]="running"
            step=dict(action=action,message=payload.get("message",""))
            rec["steps"].append(step)
            save()
            endpoint=action if action in ("story","confirm","continue","modify") else "action"
            r=client.post("/api/"+endpoint,json=payload)
            step["http"]=r.status_code
            if r.is_success:
                v=r.json()
            else:
                step["error"]=r.text[:350]
                if not v:
                    rec["status"]="error"
                    save()
                    return
            sid=game.store.authenticate(client.cookies[COOKIE_NAME])
            s=game.store.state(sid)[1]
            step["state"]=snapshot(game,s)
            step["view"]={k:v.get(k) for k in ("history","round","decision","actors","objects","allowed","ended","conflict_ended","rolls","confirmation","paused","pause_reason","model_calls","version")}
            with game.store.connection() as db:
                rec["usage"]=[dict(x) for x in db.execute("select status,input_tokens,output_tokens from model_calls order by id")]
                for row in rec["calls"]:
                    if row["step"]!=len(rec["steps"]):continue
                    for op in row.get("ops",[]):
                        res=db.execute("select value from evidence where slot=?",("tool_"+row["slot"]+"_"+op["id"],)).fetchone()
                        if res:
                            op["feedback"]={k:w for k,w in json.loads(res[0]).items() if k in ("status","note","reason","errors")}
            print(code,len(rec["steps"]),action,len(rec["calls"]),v["round"],v["decision"],v["paused"],flush=True)
            if v["ended"]:
                rec["status"]="ended"
                refreshed=client.get('/api/state').json()
                rec['refresh_ok']=all(refreshed.get(k)==v.get(k) for k in ('version','history','objects','ended','rolls','actors'))
                save()
                return
            if r.is_success and not v["paused"] and v["confirmation"]:
                payload=dict(action="confirm",confirmation_ref=v["confirmation"]["ref"])
            else:
                payload=wait_input(folder,rec)
                if not payload:return
                if payload["action"]=="continue":payload["work_ref"]=v["work_ref"]
            action=payload["action"]
            payload.update(expected_version=v["version"],command_id="step_"+str(len(rec["steps"])))
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--live",action="store_true",required=True)
    p.parse_args()
    assert VERSION=="combat-demo-0.15.3"
    directory=ROOT/datetime.now().strftime("%Y%m%d_%H%M%S")
    directory.mkdir(parents=True)
    print(directory.name,flush=True)
    with ThreadPoolExecutor(4) as pool:
        jobs=[pool.submit(run,directory,code) for code in "ABCD"]
        for job in jobs:job.result()
