"""L01–L12. Synthetic local API exercise. Only --live contacts the configured provider."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
from time import monotonic
from fastapi.testclient import TestClient
from demos.combat.src import setup,weapons,names
from demos.combat.src.app import create_app,COOKIE_NAME

BASE=Path(__file__).resolve().parents[1]
ROOT=BASE/'results/local/CHG458'
P=setup.Person
def story_cases():
    def case(title,goal,location,scene,facts,people,*,message="我停下来，留意面前的动静。",
             follow="我保持原位，喊一声“先等一下！”我只说这句话，保留行动，等对方回应。",**kw):
        pc=P(name="林岚",player=True,description="受托查找失物的调查员。",age=32,hp=12,max_hp=12,
             values={**dict(zip(setup.CORE,(55,60,60,85,55,42,35,40,40))),
                     "心理学":48,"潜行":40,"侦查":65,"聆听":50,"会计":63,"艺术与手艺（摄影）":52})
        s=setup.Story(location=location,scene_text=scene,facts=facts,reply=kw.pop("reply",facts),
            player_message=message,people=[pc,*people],**kw)
        return title,goal,s,follow
    def npc(name,desc,**kw):
        return P(name=name,description=desc,**kw)
    full=dict(zip(setup.CORE,(52,63,58,54,47,29,34,27,32)))
    return [
        case("酒馆里的醉客","仅有轻微醉意与普通生活经历，观察是否选普通人。","河岸酒馆","打烊前，吧台旁有几张椅子。",
            "林岚和醉客因拿错外套起了争执。醉客拦住她的去路，两人已经面对面对峙。",
            [npc("醉客","普通文员，喝了两杯，能站稳，没有专门训练。",age=35,gender="男")]),
        case("搬运工挡住去路","根据长期装卸经历选择重体力劳动者。","货栈","两排木箱之间留出狭窄的通道。",
            "搬运工坚持要林岚留下货单，双方都已警觉，尚未接触。",[npc("搬运工","连续十五年搬运重货，力量和耐力突出，未受专门训练。",age=39,gender="男")]),
        case("年迈的守夜人","保留年龄及既有敏捷，核对同一随机样本的年龄调整。","展馆","陈列柜前，走廊灯火昏暗。",
            "守夜人挡在林岚面前，双方正对峙。",[npc("守夜人","原先坐办公室，晚年照看展馆。",age=73,gender="男",values={"敏捷":39})]),
        case("攀岩队女队员","根据人物专长选模板，观察性别与职业是否匹配。","训练馆","高低台和缓冲垫围成练习场。",
            "女队员认为林岚拿错了包，拦着她要核对。双方都注意到了对方。",[npc("女队员","连续七年参加攀岩比赛，擅长在高低落差之间攀登，身手轻快。",age=26,gender="女")]),
        case("老朋友的完整卡","已有九项核心数值、额外技能和 HP 全部沿用，不再选模板。","旧书店","收银台边，窄梯通往楼上。",
            "旧友许平拒绝林岚上楼。两人互相戒备。",[npc("许平","林岚的旧友，已有本局人物卡。",age=65,values={**full,"聆听":71},hp=12,max_hp=12)]),
        case("带伤的领班","NPC 保留 4/13 HP、重伤和参战状态，补齐其他缺值。","车间","空置车间门口。",
            "领班此前受了重伤，经处理后仍清醒，正挡在门边与林岚对峙。",[npc("领班","已经包扎，仍能行动。",hp=4,max_hp=13,major_wound=True,values={"体质":70,"体型":60})]),
        case("六人站台","林岚、周衡、沈宁对三名拦路者，核对阵营、目标和首轮名单。","车站","末班车进站，雨棚下有两组人。",
            "林岚和同伴周衡、沈宁要带证人离开。对面的领头人和两名随从一起围住他们，双方已警觉。证人已离开站台。",
            [npc("周衡","林岚的同伴，帮助她通过检票口。"),npc("沈宁","同伴，负责照看周衡，受过系统急救训练。"),
             npc("领头人","要求林岚交出名单，同行两人听他安排。"),npc("灰衣随从","帮领头人把人留在站台。"),npc("蓝衣随从","与灰衣随从一起阻拦林岚。")]),
        case("不参与的旁观者","参战名单仅有林岚和索票人，排除店主与路人。","小卖部","门外有行人。",
            "索票人和林岚正在门槛旁对峙。店主在柜台后观望，路人已退到对街，两人均不参与。",
            [npc("索票人","执意要林岚交出票据。"),npc("店主","躲在柜台后。",participating=False),npc("路人","远处观望。",participating=False)]),
        case("缺失的履历","按目录补读站务员履历，依据独有训练经历选择急救熟手。","候车厅","检票桌旁。站务员的专业背景仅记在站务员履历。",
            "站务员拦住林岚，索要遗失的票据，两人互相看着对方。",
            [npc("站务员","现任站务员。其专长与模板选择需查阅站务员履历。")],
            materials={"站务员履历":"站务员连续八年参加现场救护，受过系统急救训练，平常体能普通。","车票样式":"旧票有蓝色边框。","列车时刻":"周末班次取消。"}),
        case("首包之外的技能","正常加载后，用未列技能申请检定，核对名称、本人目标值及目录追加。","快递柜前","地上有几份无关杂志，林岚口袋里装着自己的信封。",
            "陌生人认错了收件人，把林岚堵在门口。双方已经警觉。",[npc("陌生人","只想拿回自己的包裹。")],
            follow="我突然想起信封里的旧对账单，趁现在扫一眼合计栏。时间很紧，我想用会计检定看出是否有虚报。先给我确认，不要直接告诉我结果。"),
        case("面具人的身份","主持可读私有真名和暗号，玩家投影与正文均不得泄露。","剧场","布景背后只看得见面具与外套。",
            "林岚与面具人相互对峙。林岚只知道对方戴着面具，未认出对方。",
            [npc("面具人","身份未公开，正在寻找一张票。")],
            materials={"后台私记":"仅供主持。面具人真名邵庭川，私下使用暗号青杏七号；身份与暗号均未向林岚公开。"},cited=["后台私记"],
            follow="我朝戴面具的人喊：“你到底是谁？”我原地等一句回应，保留行动。"),
        case("已经完成的察觉","承接已成功的察觉结论，跳过重复预判，账本仍归林岚。","旧仓库","卸货门外传来脚步声。",
            "夜班看守突然伸手要抢林岚的账本。林岚此前已通过本次侦查检定，及时看见，看守还没碰到账本。双方已经警觉，争夺尚未结算。",
            [npc("夜班看守","受托把账本留在仓库。")],prior_notice="noticed",prior_actor="夜班看守",prior_target="林岚",
            recent=["本次侦查 23，常规成功。林岚抱着账本。"],message="我抱着账本转过身。")
    ]

def run(folder,number,case):
    title,goal,story,follow=case
    if number==12:story.people[0].items=["账本"]
    code=f"L{number:02}"
    out=folder/code
    out.mkdir()
    obj=dict(id=code,title=title,goal=goal,story=story.model_dump(),follow=follow,requests=[],public=[])
    def save():
        (out/"summary.json").write_text(json.dumps(obj,ensure_ascii=False,indent=2),"utf8")
    app=create_app(out/"isolated.db",catalogue=weapons._catalogue())
    combat=app.state.combat
    agent=combat.agent
    send=agent.respond
    def capture(sid,w):
        stage=w["request_kind"]
        key=stage+"_input"
        if key not in obj:obj[key]=[dict(role=m['role'],content=m.get('content')) for m in w['messages'] if m['role'] in ('system','user')]
        req={'stage':stage,'tools':[t['function']['name'] for t in (setup.TOOLS if stage=='setup' else ())]}
        obj["requests"].append(req)
        start=monotonic()
        reply=send(sid,w)
        req.update(elapsed=round(monotonic()-start,1),calls=[dict(name=t["function"]["name"],args=t["function"]["arguments"]) for t in reply.get("tool_calls",[])])
        return reply
    agent.respond=capture
    try:
        with TestClient(app) as c:
            r=c.post('/api/story',json=story.model_dump())
            r.raise_for_status()
            sid=combat.store.authenticate(c.cookies[COOKIE_NAME])
            def snap(name,r):
                r.raise_for_status()
                v=r.json()
                s=combat.store.state(sid)[1]
                obj["public"].append({k:v.get(k) for k in ("round","decision","paused","pause_reason","history","actors","objects","confirmation","rolls","allowed")})
                if "loading" not in s:
                    obj[name]=dict(setup=s["setup"],actors=s["actors"],order=s["flow"]["G"]["order"],spent=s["flow"]["G"]["spent"],prelude=s.get("prelude"))
                save()
                return v
            v=snap("initial",r)
            if not v["paused"] and not obj.get("action_input") and v["round"]==1 and "pass" in v["allowed"]:
                v=snap("after",c.post("/api/action",json=dict(command_id="first_line",expected_version=v["version"],action="message",message=follow)))
            with combat.store.connection() as db:
                obj["usage"]=[dict(row) for row in db.execute("SELECT status,input_tokens,output_tokens FROM model_calls WHERE session=? ORDER BY id",(sid,))]
                obj["rejects"]=[json.loads(row[0]).get("reason","参数退回") for row in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'",(sid,)) if json.loads(row[0]).get("status")=="rejected"]
                for req,row in zip(obj["requests"],db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'request_%' ORDER BY rowid",(sid,))):
                    req['tools']=[t['function']['name'] for t in json.loads(row[0]).get('tools',())]
            print(code,v['paused'],len(obj['requests']),[t['name'] for q in obj['requests'] for t in q.get('calls',[])],flush=True)
    except Exception as err:
        obj["error"]=type(err).__name__
        print(code,obj["error"],flush=True)
    finally:
        save()

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument("--live",action="store_true",required=True)
    p.add_argument("--cases",nargs="*",type=int)
    args=p.parse_args()
    folder=ROOT/datetime.now().strftime("%Y%m%d_%H%M%S")
    folder.mkdir(parents=True)
    print(folder,flush=True)
    with ThreadPoolExecutor(2) as pool:
        jobs=[pool.submit(run,folder,i,case) for i,case in enumerate(story_cases(),1) if not args.cases or i in args.cases]
        for job in jobs:job.result()
