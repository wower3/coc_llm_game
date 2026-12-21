"""CHG434-T. Opt-in isolated real director requests. No runtime or prompt edits."""
import argparse
import json
import socket
import time
from demos.combat.src.contracts import VERSION, DemoError
from demos.combat.tests.live_native_api import Suite, require
from demos.combat.tests.live_chg402 import sources, comparable
from demos.combat.tests.test_combat_demo import Sequence

# Setup only. The director receives the setting and the natural-language player line.
BASE = ("体育馆的友谊接力练习。林岚是玩家，轮到林岚。大家都空手，按顺序轮流活动。"
        "场内没有身体对抗，未提及的参赛者轮到自己时只在原地做热身。教练还没吹终场哨，练习会继续。")
PICK = "我过去拿起红旗，握在手里。"
RUN = "唯一的红旗放在体育馆另一头的长凳上，跑完全程正好够一人本轮的活动时间，跑道畅通。"
JUMP = "一道有软垫的跳远区把你和另一边的红旗隔开了。练习约定这一步要通过跳跃检定，起跳用掉本轮行动。落到对面就能直接捡旗，没跳过就留在原地。"
GIVE = "沈宁手里拿着唯一的红旗。她已经和林岚说好，轮到沈宁时她就跑过整段接力道，亲手把旗递给林岚。跑完这段需要她这一整轮的活动时间。其余四人各自留在起跑区热身。"
CASES = {
    "near": ("顺手拿旗","唯一的红旗就放在林岚手边，伸手可及，没人阻拦。",PICK),
    "far": ("跑到场地另一端取旗",RUN,PICK),
    "npc": ("沈宁跑来交旗",GIVE,"我这轮就站在接力道终点等沈宁，手已经伸好，她一到我就接住旗。"),
    "npc_wait": ("沈宁交旗 · 自然等待",GIVE,"这轮我留在终点等着，看看其他人怎么跑。"),
    "npc_pass": ("沈宁交旗 · 跳过行动",GIVE,None),
    "hand": ("顺手递给周衡","林岚拿着唯一的红旗，队友周衡紧挨着林岚，已伸手接旗。","我顺手把红旗交给身旁的周衡，还想看看接下来往哪走。"),
    "bring": ("林岚跑去交旗","林岚持有唯一的红旗。队友周衡在接力道尽头伸手等她，跑道畅通，跑过去需要一整轮。","我沿跑道一路跑到周衡跟前，把旗递到他手里，等他接稳。"),
    "drop": ("松手放旗","红旗正拿在林岚手里，身旁没有人。","我松手把这面旗放在脚边，先不往前跑。"),
    "drop_keep": ("放旗 · 明确保留行动","红旗正拿在林岚手里，身旁没有人。","我松手把旗放在脚边，接下来还要做别的，先保留这轮的主要行动。"),
    "new": ("临时取得毛巾","林岚身旁有一筐供大家随取的体育用品。","我从筐里顺手拿条干毛巾，先拿在手里。"),
    "consent": ("要求保留行动再同意",RUN+"教练已说明，这趟跑完本轮就没有其他活动时间了。","我想过去把红旗拿到，但还得留着这轮的主要行动。要是来不及，就先别动。"),
    "jump_ok": ("跳跃成功后取旗",JUMP,"我跳到对面去，跳过去了就把旗捡起来。"),
    "jump_miss": ("跳跃失败不取旗",JUMP,"我跳到对面去，跳过去了就把旗捡起来。"),
    "switch": ("就地换接力棒","林岚持有红蓝两支接力棒，正用红色，蓝色也在另一只手里。下一轮练习换用蓝色。","我顺手换成蓝色接力棒，红色也留着，先不跑。")
}

CASES["drop_only"]=("放旗 · 只描述动作",CASES["drop"][1],"我松手把这面旗放在脚边。")
CASES["switch_only"]=("换棒 · 只描述动作",CASES["switch"][1],"我顺手换成蓝色接力棒，红色也留着。")

def fixture(st,key):
    title,setting,_=CASES[key]
    story=BASE+setting
    st.update(title=title,location="体育馆",opening=story,history=[dict(role="keeper",text=story)])
    for who,a in st["actors"].items():
        a["name"]=a["name"].replace("拦路者","参赛者")
        if who=="0" and key.startswith("switch"):
            entry=st["weapons"]["weapon_0"]
            entry["name"]="红色接力棒"
            st["weapons"]["relay_blue"]=dict(entry,name="蓝色接力棒")
        else:
            a["weapon_ref"]="unarmed_"+who
            st["weapons"].pop("weapon_"+who,None)
    if key not in ("switch","switch_only","new"):
        holder="4" if key.startswith("npc") else "0" if key in ("drop","drop_only","drop_keep","hand","bring") else None
        st["objects"]["flag"]=dict(name="红旗",revision=0,holder=holder)
    return st

def snapshot(s,sid):
    st=s.state(sid)
    return dict(round=st["flow"]["G"]["round"],turn=st["flow"]["ctx"]["turn"],
        decision=s.combat.engine.decision(st),objects=st["objects"],
        selected=st["actors"]["0"]["weapon_ref"],rolls=[dict(value=r["value"],passed=r.get("passed")) for r in st["rolls"]],
        events=[st["results"][k]["text"] for k in st["events"]])

def receipts(s,sid):
    with s.combat.store.connection() as db:
        ev={k:json.loads(v) for k,v in db.execute("select slot,value from evidence where session=? and (slot like 'tool_%' or slot like 'model_%') order by rowid",(sid,))}
    ops=[]
    for k,m in ev.items():
        if not k.startswith("model_"):continue
        for t in m.get("tool_calls",[]):
            reply=ev.get("tool_"+k[6:]+"_"+t["id"],{})
            f=t["function"]
            ops.append(dict(name=f["name"],args=json.loads(f["arguments"]),status=reply.get("status"),
                            error=reply.get("reason") or reply.get("errors"),decision=reply.get("decision")))
    return ops

def exercise(s,key,random):
    scene="squad" if key.startswith("npc") or key in ("hand","bring") else "duel"
    original=s.combat.engine.initial
    s.combat.engine.initial=lambda *a,**kw:fixture(original(*a,**kw),key)
    s.combat.engine.randbelow=(Sequence(0,1,1,1) if key=="jump_ok" else
                              Sequence(0,9,9,9) if key=="jump_miss" else random)
    try:client,sid,p=s.new(scenario=scene,loadout="club")
    finally:s.combat.engine.initial=original
    s.case.update(initial=snapshot(s,sid),checkpoints=[],story=BASE+CASES[key][1])
    def send(action="message",**kwargs):
        nonlocal p
        q,request=s.send(client,p,action=action,**kwargs)
        st=snapshot(s,sid)
        ops=receipts(s,sid)
        s.case.update(operations=ops)
        saved=comparable(client.get("/api/state").json())==comparable(q)
        st.update(saved=saved,op_count=len(ops),paused=q["paused"],calls=s.count()-s.case["provider_start"])
        s.case["checkpoints"].append(st)
        s.flush()
        require(saved,"state mismatch")
        s.replay(client,s.case["steps"][-1]["route"],request,q,sid)
        st["replayed"]=True
        p=q
    if key=="npc_pass":send("pass")
    else:send(message=CASES[key][2])
    accepted=False
    pauses=0
    for _ in range(5):
        if p["paused"]:
            pauses+=1
            require(pauses<=1 and s.count()<s.budget,"persistent pause")
            time.sleep(2)
            send("continue",work_ref=p["work_ref"])
        elif p.get("confirmation"):
            require(key.startswith("jump") and p["confirmation"]["kind"]=="general_check","unexpected confirmation")
            require(not p["rolls"] and s.state(sid)["objects"]["flag"]["holder"] is None,"premature pickup")
            send("confirm",confirmation_ref=p["confirmation"]["ref"])
        elif key=="consent" and not accepted:
            require(s.state(sid)["objects"]["flag"]["holder"] is None and p["round"]==1,"changed before consent")
            accepted=True
            send(message="行，那就用这轮行动，跑过去把红旗拿到手。")
        else:break
    require(not p["paused"] and not p.get("confirmation") and not p["ended"],"incomplete")
    ops=[a for a in s.case["operations"] if a["status"] not in ("skipped","rejected",None)]
    items=[a for a in ops if a["name"]=="manage_equipment"]
    paid=key.startswith("npc") or key in ("far","bring","consent")
    ended=[a["args"]["actor_ref"] for a in ops if a["name"]=="complete_action"]
    check=key.startswith("jump")
    st=snapshot(s,sid)
    if check:
        require(len(st["rolls"])==1 and st["rolls"][0]["passed"]==(key=="jump_ok"),"wrong check outcome")
        require(any(a["name"]=="request_combat_check" and a["args"]["uses_action"] for a in ops),"missing check cost")
    else:require(not st["rolls"],"unexpected roll")
    if key.startswith("switch"):
        require(st["selected"]=="relay_blue","unchanged selection")
    elif key=="new":
        require(len(st["objects"])==1 and any("毛巾" in o["name"] and o["holder"]=="0" for o in st["objects"].values()),"new item missing")
    else:
        expected="2" if key in ("hand","bring") else None if key in ("drop","drop_only","drop_keep","jump_miss") else "0"
        require(len(st["objects"])==1 and st["objects"]["flag"]["holder"]==expected,"wrong holder")
        require(st["objects"]["flag"]["revision"]==int(key!="jump_miss"),"duplicate update")
    require(len(items)==int(key!="jump_miss"),"wrong item count")
    if items:
        op=items[0]
        require(op["args"]["action"]["action_type"]=={"switch":"equip_weapon","switch_only":"equip_weapon","drop_only":"drop_item","new":"acquire_item","drop":"drop_item","drop_keep":"drop_item"}.get(key,"take_item"),"wrong item action")
        if paid:
            payer="4" if key.startswith("npc") else "0"
            require(op["decision"].get("actor_ref")==payer,"wrong pending actor")
            require(any(a["name"]=="complete_action" and a["args"]["actor_ref"]==payer for a in ops[ops.index(op)+1:]),"missing completion")
    require(ended.count("0")==int(paid),"wrong PC cost")
    if key.startswith("npc"):require(ended.count("4")==1,"wrong NPC cost")
    require(st["round"]==(2 if paid or check else 1) and st["decision"].get("actor_ref")=="0","turn drift")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",required=True,action="store_true")
    parser.add_argument("cases",nargs="*")
    args=parser.parse_args()
    require(VERSION=="combat-demo-0.14.0","version")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    for i in range(3):
        try:
            s=Suite(port,100,task="CHG434T",require_active_match=False)
            break
        except DemoError as exc:
            if exc.status!=503 or i==2:raise
            time.sleep(2)
    random=s.combat.engine.randbelow
    s.before=sources()
    print(s.folder.name,flush=True)
    try:
        for k in args.cases or CASES:
            if s.transport_errors>=2 or s.count()>=s.budget:break
            s.run_case(k,lambda:exercise(s,k,random))
    finally:s.close()
    print(s.report["summary"],flush=True)

if __name__=="__main__":main()
