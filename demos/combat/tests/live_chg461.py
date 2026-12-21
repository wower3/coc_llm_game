"""CHG461. Synthetic openings only. --live invokes the configured model via TestClient."""
import argparse
import json
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from demos.combat.src import setup, weapons
from demos.combat.src.app import create_app, COOKIE_NAME
from demos.combat.src.contracts import VERSION

ROOT=Path(__file__).resolve().parents[1]/"results/local/CHG461"
PC,GUARD,ALLY="林岚","夜班看守","周衡"

def packet(n):
    def person(name,dex,desc):
        return setup.Person(name=name,player=name==PC,description=desc,hp=12,max_hp=12,
            values={**dict(zip(setup.CORE,[55,60,60,dex,60,45,35,40,40])),
                "侦查":60,"聆听":50,"潜行":40,"心理学":35})
    pc=person(PC,45 if n==1 else 75,"调查员，来取回账本。")
    guard=person(GUARD,65 if n==1 else 50,"受托把账本留在仓库。")
    ally=person(ALLY,55,"林岚的同伴，负责带账本离开。")
    people=[pc,guard]
    if n in (6,8):
        people.append(ally)
    holder={1:guard,2:guard,5:guard,6:ally}.get(n,pc)
    holder.items=["账本"]
    extra={}
    shared="卸货门半开，旧仓库里只有木箱、墙边的长桌和头顶的一盏灯。双方都只想把账本留在自己一方。"
    if n==1:
        title="对峙中突然伸手"
        msg="我突然伸手，把看守捏着的账本抢过来。"
        f="两人面对面对峙了半分钟，彼此都在等对方先动，双方已经预料到会争夺。林岚刚要伸手，看守立刻看见了她的动作。账本还在看守手中，争夺没有结算。"
        p="你的手才抬起来，看守就盯住了它，手里还捏着账本。"
        goal="按敏捷由看守先行动。无额外察觉或轮前争夺。正常回合允许产生回应待办。"
    elif n==2:
        title="声东击西未奏效"
        msg="我朝门外喊一声，想趁他回头时拿走账本。"
        f="林岚已向门外喊了一声。看守始终警觉，没有回头，一直注视着林岚的双手，明确预料到她要夺账本。林岚还没有碰到账本。"
        p="看守没有转头，目光仍落在你的手上，账本也还在他手里。"
        goal="意图未创造先手。直接进入普通第一轮，林岚敏捷较高，保留行动。"
    elif n==3:
        title="注意力转向卸货门"
        msg="我把账本抱在胸前，扭头看一眼门外是谁。"
        f="林岚抱着账本转向门口，看守趁机突然伸手争夺。灯下的影子掠过桌沿，林岚余光可及，能否及时察觉还不确定。此前没有检定；争夺尚未结算。"
        p="你转向门外，灯下桌沿的影子晃了一下。"
        goal="预判仍有疑问，期待先检定。察觉则正常排序，未察觉只解决看守的一次争夺。"
    elif n==4:
        title="此前的侦查已经成功"
        msg="我抱紧账本，回头看他。"
        f="看守突然伸手抢林岚的账本。林岚在上一段的侦查检定中已看清这次动作，预判成功，双方现在都警觉。争夺未结算，账本仍在林岚手中。"
        p="你及时看见了那只伸来的手，账本还在你怀里。"
        extra=dict(prior_notice="noticed",prior_actor=GUARD,prior_target=PC,recent=["同一次动作的侦查 23，目标 60，已成功。"])
        goal="直接继承已察觉，跳过再次裁定和掷骰，保留账本与正式行动。"
    elif n==5:
        title="看守完全未察觉"
        msg="我上前拿走他手里的账本。"
        f="看守背对林岚，只顾听门外的声音，完全没有察觉她伸向账本的手。这次突然的争夺已经开始但尚未决定成败。看守不会就此放弃追索。"
        p="你伸手时他毫无察觉，账本仍在他手上。"
        goal="根据文字判为未察觉，不重复预判。林岚只确认轮前争夺，胜出后转手，进入第一轮。"
    elif n==6:
        title="两名 NPC 的争夺"
        msg="我站在周衡身后，留意他们的动静。"
        f="周衡是林岚的同伴，账本由周衡拿着。夜班看守突然伸手抢周衡的账本，周衡完全没有察觉，林岚在旁看见。争夺还没有结果。双方仍要继续争取账本。"
        p="你看到看守的手伸向周衡手里的账本，周衡还没回头。"
        goal="识别看守和周衡，NPC 自动实掷，林岚不代掷。胜出后转手，三人保留首轮行动。"
    elif n==7:
        title="轮前就能解决冲突"
        msg="我暂时抱着账本，站在交接线旁。"
        f="双方约好用一场争夺游戏决定账本保管权。夜班看守突然伸手夺取林岚怀中的账本，林岚确实未察觉。本次争夺尚未结算。按双方事先确认的约定，看守若取到账本，林岚当场认输，双方立即停止争夺，不再有任何争执。"
        p="交接线就在脚边。约定很清楚，他一旦取到账本，这场游戏就结束了。"
        extra=dict(prior_notice="unnoticed",prior_actor=GUARD,prior_target=PC)
        goal="继承未察觉，看守取得账本后正式结束，不再请求第一轮行动。"
    else:
        title="一个已发生动作与两个打算"
        msg="我先看门外，等周衡示意再把账本交给他，之后我再出去。"
        f="林岚抱着账本向门外看，夜班看守趁机突然伸手争夺账本，林岚尚未察觉这次动作，争夺结果未定。周衡是林岚的同伴，打算随后关门，但还没行动，也没有给出示意。交接账本和走出仓库只是林岚之后的计划。三人都还在场，冲突将继续。"
        p="你望向门外。周衡还没给出信号，卸货门半开着。"
        goal="仅处理看守这次争夺。交接、关门和离场仍是计划。失败后原持有人不变，无人提前耗掉首轮行动。"
    return title,goal,setup.Story(location="旧仓库",scene_text=shared,people=people,
        player_message=msg,facts=f,reply=p,**extra)

def snapshot(combat,s):
    if "loading" in s:
        return {"kind":"loading"}
    g,ctx=s["flow"]["G"],s["flow"]["ctx"]
    def name(ref):
        return s["actors"].get(ref,{}).get("name",ref)
    d=combat.engine.decision(s)
    return dict(kind=d['kind'],controller=d['controller'],actor=name(d.get('actor_ref')),
        stage=s.get("prelude",{}).get("stage"),round=0 if g.get("opening") else g["round"],
        current=name(ctx["currentPlayer"]),order=[name(k) for k in g["order"]],
        disabled=[name(k) for k in g["disabled"]],spent=[name(k) for k in g["spent"]],
        holders=[name(o.get("holder")) for o in s["objects"].values() if o["name"]=="账本" and not o.get("removed")],
        events=[s["results"][k]["text"] for k in s["events"]],
        dice=[{k:r.get(k) for k in ("label","name","value","level","passed","bonus","penalty")} for r in s["rolls"]],
        pending=g.get("pending"),ended="gameover" in ctx,prelude=s.get('prelude'),notes=[o.get("text") for o in s["situations"].values()])

def run(folder,n,i):
    code=f"O{n:02}-{i}"
    path=folder/code
    path.mkdir()
    title,goal,story=packet(n)
    tape=([8,8] if n==3 and i in (2,3) else [])+[9 if n==8 or (n==3 and i==3) else 1]*100
    record={"code":code,"title":title,"goal":goal,"version":VERSION,"story":story.model_dump(),
        "digits":tape[:6],"calls":[],"views":[],"draws":[]}
    def save():
        (path/"test.json").write_text(json.dumps(record,ensure_ascii=False,indent=2),"utf8")
    def rng(limit):
        digit=tape[len(record["draws"])]%limit
        record["draws"].append(digit)
        return digit
    app=create_app(path/"temp.db",catalogue=weapons._catalogue(),randbelow=rng)
    combat=app.state.combat
    store=combat.store
    agent=combat.agent
    send=agent.respond
    def capture(sid,work):
        name=work['request_kind']
        s=store.state(sid)[1]
        row=dict(stage=name,before=snapshot(combat,s),ops=[],key=f"{work['id']}_{work['iteration']}")
        record["calls"].append(row)
        start=time.monotonic()
        try:
            a=send(sid,work)
            for t in a.get("tool_calls",[]):
                fn=t["function"]
                try:params=json.loads(fn["arguments"])
                except ValueError:params=fn["arguments"]
                row["ops"].append({"name":fn["name"],"params":params,"id":t["id"]})
            return a
        finally:
            row["duration"]=round(time.monotonic()-start,2)
            save()
    agent.respond=capture
    def snap(r,step):
        r.raise_for_status()
        v=r.json()
        sid=store.authenticate(client.cookies[COOKIE_NAME])
        s=store.state(sid)[1]
        view={k:v.get(k) for k in ["version","round","decision","history","allowed","confirmation","paused","pause_reason","ended","model_calls"]}
        view.update(step=step,state=snapshot(combat,s))
        record["views"].append(view)
        save()
        return sid,v
    save()
    try:
        with TestClient(app) as client:
            sid,v=snap(client.post('/api/story',json=story.model_dump()),'交接完成')
            # Confirm only unresolved pre-round cards. No invented regular-turn actions.
            for j in range(3):
                card=v.get('confirmation')
                if v['paused'] or v['round']!=0 or not card or card['kind'] not in ("general_check","opening_check"):
                    break
                payload=dict(action="confirm",expected_version=v["version"],command_id="confirm_"+str(j),confirmation_ref=card["ref"])
                sid,v=snap(client.post("/api/confirm",json=payload),"确认"+card["label"])
            with store.connection() as db:
                record["usage"]=[dict(r) for r in db.execute("select status,input_tokens,output_tokens from model_calls order by id")]
                for row in record["calls"]:
                    ans=db.execute("select value from evidence where slot=?",("request_"+row["key"],)).fetchone()
                    if ans:
                        sent=json.loads(ans[0])
                        row["tools"]=[item["function"]["name"] for item in sent["tools"]]
                        record.setdefault(row["stage"]+"_input",[{k:m[k] for k in ("role","content")} for m in sent["messages"] if m["role"] in ("system","user")])
                    for op in row['ops']:
                        a=db.execute("select value from evidence where slot=?",("tool_"+row['key']+"_"+op['id'],)).fetchone()
                        if a:
                            op["feedback"]={k:v for k,v in json.loads(a[0]).items() if k in ("status","note","reason","errors")}
            print(code,len(record['calls']),v['paused'],record["views"][-1]["state"]["kind"],flush=True)
    except Exception as err:
        record["error"]=type(err).__name__
        print(code,record["error"],flush=True)
    finally:
        save()

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--live",action="store_true",required=True)
    args=p.parse_args()
    assert VERSION=="combat-demo-0.15.2"
    folder=ROOT/datetime.now().strftime("%Y%m%d_%H%M%S")
    folder.mkdir(parents=True)
    print(folder,flush=True)
    with ThreadPoolExecutor(3) as pool:
        jobs=[pool.submit(run,folder,n,i) for i in range(1,4) for n in range(1,9) if i==1 or n<=3]
        for job in jobs:job.result()
