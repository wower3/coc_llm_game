"""Isolated CHG465 probes. Use --live to request real model replies."""
import argparse
import json
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from fastapi.testclient import TestClient
from demos.combat.src import setup,weapons
from demos.combat.src.app import create_app,COOKIE_NAME
from demos.combat.src.contracts import VERSION
from demos.combat.tests.live_chg463 import story,person,dump

def scenario(code):
    if code=="G":return story("B")
    if code=="D":
        return story("D")
    if code=="E":
        s=story("C")
        s.facts="林岚、沈宁、周衡和领队、阿洛、小田分成两队争车票。小田已经进入没有别的出口的值班间，门已合拢，搭扣只能从外面扣上或松开。里面无法自行开锁，隔门听不清说话。搭扣还开着，六人都在参与争抢。双方已经看清彼此，尚未开始行动。"
        s.player_message="我要把小田隔在里面。"
        s.reply="小田在门后，门外的搭扣就在你手边。"
        return s
    if code=="F":
        return setup.Story(location="分拣门旁",scene_text="一扇沉重的分拣门，两边各有一个门把。双方已经对峙，林岚和小田正拽着各自一侧的把手。",
            facts="林岚在外侧抵住门，小田在里侧要把门关上。双方都有准备。小田先行动，想把门从林岚手里拉过来关上，两人的争夺尚未分出结果。",
            reply="门还卡在中间。你握着外把手，能感觉到小田从另一边拉扯。",player_message="我还抓着门把，先看小田往哪边使劲。",
            people=[person("林岚",48,"调查员"),person("小田",76,"一定要争回门把把门关上。")])
    if code=="C":
        return setup.Story(location="行李厅",scene_text="小田在值班间门里，林岚在门外。二人纠缠了好一阵，都清楚彼此的动作。门开着。",
            facts="双方对峙，尚未分出结果。小田一定要先用手拉上门，把林岚隔在外面。林岚还没表态。只要门关上两人就停止争执。",
            reply="小田抓住门把，正看着你。",player_message="我看看他要做什么。",
            people=[person("林岚",48,"调查员"),person("小田",76,"想把门关上，让林岚留在外面。")])
    a=story("A")
    if code=="B":
        a.location="蓝鲸酒馆"
        a.scene_text="吧台中央摆放着一条红绸。这场比赛只要抢到红绸就赢，双方立刻停手。"
        a.people[1].items=[]
        a.people[1].description="与林岚玩抢红绸比赛的值夜人。"
        a.facts="吧台上的红绸尚无人持有。林岚突然伸手去拿，夜班看守背对着她，先前已经判定他没察觉这次争夺。尚未决出谁取得红绸。"
        a.player_message="我趁他没留意，一把抓起吧台上的红绸。"
        a.reply="你伸手时，看守还背对着你，红绸就搁在台面上。"
    return a

def run(root,code):
    folder=root/code
    folder.mkdir()
    data=dict(version=VERSION,code=code,steps=[],calls=[])
    packet=scenario(code)
    data["packet"]=packet.model_dump()
    # The original two-versus-two fixture needs a winning opposed roll, not a tie.
    tape=iter([1,1,1,8,8,8] if code=="G" else [])
    app=create_app(folder/"trace.db",catalogue=weapons._catalogue(),randbelow=lambda n:next(tape,1)%n)
    combat=app.state.combat
    agent=combat.agent
    send=agent.respond
    def save():
        dump(folder/"test.json",data)
    def capture(sid,w):
        s=combat.store.state(sid)[1]
        r={"slot":f"{w['id']}_{w['iteration']}","stage":w["request_kind"],"ops":[]}
        if "loading" not in s:
            r.update(before=combat.engine.decision(s),round=s["flow"]["G"]["round"])
        data["calls"].append(r)
        save()
        a=send(sid,w)
        for o in a["tool_calls"]:
            r["ops"].append(dict(id=o["id"],name=o["function"]["name"],args=json.loads(o["function"]["arguments"])))
        save()
        return a
    agent.respond=capture
    with TestClient(app) as client:
        res=client.post("/api/story",json=packet.model_dump())
        messages=0
        while True:
            res.raise_for_status()
            v=res.json()
            s=combat.store.state(combat.store.authenticate(client.cookies[COOKIE_NAME]))[1]
            step={k:v.get(k) for k in ("version","round","decision","paused","ended","confirmation","allowed","history","objects","model_calls")}
            step.update(effects=s.get("effects"),disabled=s.get("flow",{}).get("G",{}).get("disabled"),rolls=v.get("rolls",[]))
            data["steps"].append(step)
            with combat.store.connection() as db:
                data["usage"]=[dict(z) for z in db.execute("select status,input_tokens,output_tokens from model_calls order by id")]
                for r in data["calls"]:
                    for o in r["ops"]:
                        if "result" in o:continue
                        resp=db.execute("select value from evidence where slot=?",("tool_"+r["slot"]+"_"+o["id"],)).fetchone()
                        if resp:o["result"]={k:v for k,v in json.loads(resp[0]).items() if k in ("status","reason","errors","note")}
            save()
            print(code,v["model_calls"],v["round"],v["decision"],v["paused"],flush=True)
            if v["ended"] or v["paused"]:break
            if v["confirmation"]:
                cmd=dict(action="confirm",confirmation_ref=v["confirmation"]["ref"])
            elif code=="D" and v["round"]<=3 and messages<9:
                if "dodge" in v["allowed"]:
                    msg="我选择闪避，尽量留在闸门附近。"
                elif messages==0:
                    msg="还有三轮就能上船了。我把登船许可举到玻璃窗前给巡查员看，边跟他解释边守着黄线，尽量和他周旋过这一轮。"
                else:
                    msg="我把这一轮用来等绿灯，留在闸门边，别跟他动手，看看巡查员要做什么。"
                cmd=dict(action="message",message=msg)
                messages+=1
            elif code=="G" and not messages:
                cmd=dict(action="message",message="我从桌边抖开一块厚桌布挡住邱姐的视线，趁这一下把吧台上的红绸兜进手里。周衡，帮我挡一挡小叶！")
                messages+=1
            elif code in "CEF" and not messages:
                msg=("我退开，让他关门，完全不阻拦。这也正是我想要的。" if code in "CF" else
                     "我把外面的搭扣扣牢，让小田暂时出不来，然后喊大家先停一停，听我说句话。")
                cmd=dict(action="message",message=msg)
                messages+=1
            else:break
            cmd.update(expected_version=v["version"],command_id="command_"+str(len(data["steps"])))
            res=client.post("/api/action",json=cmd)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--live",action="store_true",required=True)
    p.add_argument("--cases",default="ABCDEFG")
    args=p.parse_args()
    assert VERSION=="combat-demo-0.16.0" and set(args.cases)<=set("ABCDEFG")
    root=Path(__file__).resolve().parents[1]/"results/local/CHG465"/datetime.now().strftime("%Y%m%d_%H%M%S")
    root.mkdir(parents=True)
    print(root.name,flush=True)
    with ThreadPoolExecutor(3) as pool:
        for job in [pool.submit(run,root,c) for c in args.cases]:job.result()
