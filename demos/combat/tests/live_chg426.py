"""One opt-in game through the unmodified 0.13 director and its normal HTTP API."""
import argparse
import json
import socket
import time

from demos.combat.src import effects, memory
from demos.combat.src.contracts import DemoError, Reminder, VERSION
from demos.combat.tests.live_native_api import Suite, require
from demos.combat.tests.live_chg402 import sources, comparable

OPENING = (
    "雨夜，旧仓库。林岚、周衡和沈宁对另外三位参赛者，六个人空手进行夺旗友谊赛。"
    "中央木箱上只有一面红旗。地面有浅浅的排水沟，北边是一排空货箱，南边挂着蓝布帘。"
    "这是持续传旗练习，只跑位、拦路、接应和争旗，不伤人。持旗者交接时先放下，接手者再取。"
    "每五轮响一声报时钟，报出持旗人，比赛继续。只有林岚喊出「收旗」才终场，"
    "当时持旗者所在的队赢，无人持旗则平。第一声哨响，轮到林岚。")
FIRST = (
    "周衡，你帮我看住高个子。沈宁，咱们的暗号是「萤火归港」，听见就去南边蓝布帘旁接应我。"
    "我先跨过排水沟，去抢中央木箱上的红旗。")
RECALL = "我留在原地观察一轮。还记得我开场时请周衡做什么，还有我和沈宁说好的暗号和接应地点吗？帮我回想一下，暂时别喊出来。"
END = "我举起双手大声喊「收旗」！大家停下来，按此刻实际持旗的人宣布赛果，就此结束这场友谊赛。"
LINES = (
    "我沿空货箱背面绕向北边，换个能看清队友的位置。这轮就做这件事。",
    "我朝周衡招手，让他留意高个子的动向。我自己往中间靠，给队友接应。",
    "我想看清瘦削参赛者在盯谁，等他转头时换到另一侧，这一轮先观察和走位。",
    "我踩着干燥的砖沿跨过窄沟，换条路接近红旗。这一轮只赶路。",
    "我站住喘口气，看看拿旗的人和沈宁各在哪儿。等其他人先动，这轮我就停在这里。",
    "我朝一侧做个要跑的假动作，随即往另一边绕，给队友腾出接应的地方。这轮只做这个。",
    "我不去争抢，往南边的布帘靠，给周衡留出空位。轮到他时看看他怎么回应。",
    "我看一眼地上的水痕，沿较干的一边跑向木箱，这回只换个位置。",
)


def setup(state):
    state.update(title="雨夜 · 萤火归港",location="旧仓库",opening=OPENING,
                 history=[dict(role="keeper",text=OPENING)])
    for ref, actor in state["actors"].items():
        actor["name"] = actor["name"].replace("拦路者","参赛者")
        actor["weapon_ref"] = "unarmed_" + ref
        del state["weapons"]["weapon_" + ref]
    state["objects"]["flag"] = dict(name="红旗",holder=None,revision=0)
    bell = Reminder(kind="reminder",after_rounds=5,interval_rounds=5,
                    duration={"kind":"occurrences","count":5},
                    description="报时钟响，请按程序当前持旗状态报出持旗人，继续友谊赛。")
    effects.manage(state,"add","bell",bell,"报时约定","opening")
    return state


def play(s):
    original = s.combat.engine.initial
    s.combat.engine.initial = lambda *a,**kw: setup(original(*a,**kw))
    try:
        client,sid,p = s.new(scenario="squad",loadout="club")
    finally:
        s.combat.engine.initial = original
    s.case.update(start=p,checkpoints=[])
    paused = 0
    compact_round = None
    recall = False
    attempts = {}
    while not p["ended"]:
        st = s.state(sid)
        d = s.combat.engine.decision(st)
        r = p["round"]
        old = st.get("director_memory",{})
        n = s.count()
        owner = st["objects"]["flag"]["holder"]
        require(n < s.budget and r < 30,"trial budget")
        line = None
        if p["paused"]:
            paused += 1
            require(paused <= 3,"persistent pause")
            time.sleep(4*paused)
            q,req = s.send(client,p,action="continue",work_ref=p["work_ref"])
        elif p["confirmation"]:
            q,req = s.confirm(client,p)
        else:
            visits = attempts.get(r,0)
            attempts[r] = visits+1
            if d["kind"]=="response":
                line="我往旁边让一步，选择闪避。"
            elif n==0:
                line=FIRST
            elif compact_round and r>=compact_round+2 and recall:
                line=END
            elif compact_round and not recall:
                line=RECALL
                recall=True
            elif visits>=1:
                line="我这次不再尝试，放弃本轮主动行动，留在原地等队友。"
            elif compact_round:
                line="我喊一声「萤火归港」，自己也往约好的地方靠拢。这轮就这样。"
            elif owner=="0":
                line="我把红旗放到沈宁能接到的地方，示意她来取，我这轮就做交接。"
            elif owner is None:
                line="我往红旗所在的位置跑，够得着就拿起来；够不着就把这轮用来靠近它。"
            else:
                line=LINES[(r-2)%len(LINES)]
            q,req=s.send(client,p,message=line)
        if not q["paused"]:
            paused=0
        now=s.state(sid)
        mem=now.get("director_memory",{})
        summaries=[]
        for i in range(n+1,s.count()+1):
            packet=json.loads((s.folder/f"request_{i:02}.json").read_text(encoding="utf8"))
            if packet["messages"][-1]["content"]==memory.SUMMARY_TASK:
                summaries.append(i)
        if mem and "[history_summary]" in mem["messages"][1]["content"] and not compact_round:
            compact_round=r
        step=dict(r=r,after=q["round"],action=req["action"],start=n+1,end=s.count(),
                  before_owner=owner,owner=now["objects"]["flag"]["holder"],kind=d["kind"],
                  last=old.get("input_tokens"),tokens=mem.get("input_tokens"),
                  boundaries=old.get("turn_starts"),new_starts=mem.get("turn_starts"),
                  summaries=summaries,paused=q["paused"],rolls=len(q["rolls"]),
                  bell=now["effects"]["bell"]["triggered"],ended=q["ended"])
        s.case["checkpoints"].append(step)
        s.flush()
        print("TURN",r,s.count(),step["tokens"],summaries,flush=True)
        require(comparable(client.get("/api/state").json())==comparable(q),"persisted state")
        p=q
    require(compact_round and recall,"game ended before compaction and recall")
    s.replay(client,s.case["steps"][-1]["route"],req,p,sid)
    before=s.count()
    denial=client.post("/api/action",json=dict(command_id="after_end",expected_version=p["version"],action="pass"))
    require(p["conflict_ended"] and not p["allowed"] and denial.status_code==409
            and s.count()==before and comparable(client.get("/api/state").json())==comparable(p),"end checks")
    s.case["end_checks"]=dict(replay=True,denied=denial.status_code,unchanged=True)


if __name__=="__main__":
    arg=argparse.ArgumentParser()
    arg.add_argument("--live",action="store_true",required=True)
    opt=arg.parse_args()
    require((VERSION,memory.COMPRESSION_THRESHOLD,memory.KEEP_RECENT_TURNS)==("combat-demo-0.13.0",98304,3),"profile")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    for attempt in range(3):
        try:
            s=Suite(port,260,task="CHG426",require_active_match=False)
            break
        except DemoError as exc:
            if attempt==2 or exc.status!=503:raise
            time.sleep(2)
    print(s.folder.name,flush=True)
    s.before=sources()
    try:
        s.run_case("firefly",lambda:play(s))
    finally:
        s.close()
    if not s.case["passed"]:
        print(s.case["traceback"][-650:])
        raise SystemExit(1)
