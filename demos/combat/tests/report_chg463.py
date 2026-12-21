"""Offline audit and interactive report for the complete CHG463 encounters."""
from html import escape
import sqlite3,json,re
from pathlib import Path

base=Path(__file__).resolve().parents[1]/"results"
folder=base/"local/CHG463/20261216_165727"
cases=[json.loads((folder/c/"test.json").read_text("utf8")) for c in "ABCD"]
labels=dict(A="仓库夺账",B="酒馆抢绸",C="车站争票",D="渡口逃脱")
themes=dict(A="1 对 1",B="2 对 2",C="3 对 3",D="限时逃脱")
notes={
"A":"账本从看守转到林岚，林岚随后认输并交回原件。两次变化均有记录。第 7 次请求尝试使用目录外的说服检定，被拒后导演改为普通交涉。另有两段回应选项把反击胜出说成只拨开对方，本场玩家选择了闪避，未实掷反击。",
"B":"林岚用桌布兜住红绸，在周衡掩护下把它带到长凳。第二轮得手，直到第三轮冲刺成功才补登记。另有一处交接偏差，加载时给邱姐的目标写成带到对方长凳，约定是带到自己一侧。推搡中小叶确实损失 3 点生命。",
"C":"两队六人均行动。林岚第二轮让开门板，第三轮扣上搭扣。小田在门后仍有行动机会，只敲门喊话。第四轮交票认输，双方退出，程序在第五轮开头标记结束。车票最终由领队持有。",
"D":"首包已有第三轮末开闸的事实。导演第一次答复说第一轮已过，程序仍停在第一轮。此后第三轮末如期写出开闸，第四轮林岚过线登船。全程没有登记开闸提醒，无法据此验证自动提醒是否生效。"
}
pins={
("A",2):"轮前取得账本，物品与正文同步更新。",
("A",3):"第 7 次请求的说服检定被退回。核对这里的反击说明与第三场真实反击结果。",
("A",6):"主动认输并交还原件，账本完成第二次转手。",
("B",1):"看加载提案中的邱姐目标。剧情中红绸已在吧台，但无人持有，交接物品列表为空。",
("B",2):"厚桌布直接取得。第 3 次请求想用 take_item 转移红绸，因未登记被退回，导演改成文字局面。",
("B",5):"第一轮结束。周衡反击导致小叶损失 3 点生命。测试脚本在落盘后写报告快照时遇到文件替换错误，后续从独立副本接续。",
("B",7):"判定成功，正文说红绸归林岚。第 23 次请求在邱姐行动时为玩家补登记，被程序退回。此时物品栏仍只有厚桌布。",
("B",9):"第 29、34 次请求再次尝试登记红绸，均被退回。正文仍按已取得处理。",
("B",11):"周衡掩护带来 1 颗奖励骰，敏捷候选 35 和 95，采用 35。第 38 次请求在本次检定结算时补登记红绸。",
("C",3):"林岚第一次关门失败，小田反击，林岚损失 1 点生命。另有多组 NPC 独立行动。",
("C",8):"玩家愿意让小田自己关门。第 43 次请求尝试放弃回应被退回，随后用两颗惩罚骰处理闪避。",
("C",9):"门关上了。第 46 次请求把 situations 字段当工具调用，程序拒绝后继续。小田仍可参与。",
("C",10):"已扣上外侧搭扣。第 54 次请求仍为小田安排行动，内容是隔着门喊话和敲门。没有隔门争票。",
("D",2):"正文称第 1 轮过去，状态仍是第 1 轮，林岚的正式行动尚未消耗。",
("D",3):"第 3 次请求尝试让巡查员先行动，被程序拦截，补交林岚行动后才推进。",
("D",11):"从第三轮到第四轮，导演写出绿灯和开闸。没有定时工具记录。",
("D",14):"巡查员未能拦住林岚。林岚过线登船，冲突结束。"
}
def esc(x):return escape(str(x),quote=True)
def prose(x):
    return re.sub(r"\*\*(.+?)\*\*",r"<strong>\1</strong>",esc(x))
def detail(title, data):
    return f'<details><summary>{esc(title)}</summary><pre>{esc(json.dumps(data,ensure_ascii=False,indent=2))}</pre></details>'
def link(key,label):
    return f'<a href="#{key}">{esc(label)}</a>'
def metric(value,label):
    return f'<div class="stat"><strong>{value}</strong><small>{label}</small></div>'
def metrics(rows):
    i=sum(r['input_tokens'] for r in rows)
    o=sum(r['output_tokens'] for r in rows)
    hit=sum(r['hit'] for r in rows)
    return len(rows),i,o,hit,100*hit/i
def status(r):
    return [(op.get('feedback') or {}).get('status') for op in r['ops']]
def audit(x):
    c=x["code"]
    end=x["steps"][-1]
    assert x['version']=="combat-demo-0.15.3" and x["status"]=="ended"
    assert end["view"]["ended"] and end["view"]["conflict_ended"] and x["refresh_ok"]
    assert len(x["calls"])==len(x["usage"])==end["view"]["model_calls"]
    assert all(t["http"]==200 and not t["view"]["paused"] for t in x["steps"])
    dbfile=folder/c/("resume.db" if c=="B" else "trace.db")
    with sqlite3.connect(dbfile.resolve().as_uri()+'?mode=ro',uri=True) as db:
        st=json.loads(db.execute("select payload from sessions").fetchone()[0])
        assert "gameover" in st["flow"]["ctx"] and not st["steps"] and not st.get("work") and not st.get("exchange")
        assert st["history"]==end["view"]["history"]
        assert len(st['rolls'])==len(end['view']['rolls'])
        assert db.execute("select count(*) from commands where status='complete'").fetchone()[0]==len(x['steps'])-1
        assert db.execute("select count(*) from model_calls").fetchone()[0]==len(x['calls'])
        assert len(st["actors"])==dict(A=2,B=4,C=6,D=2)[c]
        if c=="A":assert [(v["holder"],v["revision"]) for v in st["objects"].values()]==[("1",2)]
        if c=="B":
            assert [v["name"] for v in x["steps"][6]["view"]["objects"]]==["厚桌布"]
            assert [v["name"] for v in end["view"]["objects"]]==["厚桌布","红绸"]
        if c=="C":
            assert not x["steps"][9]["state"]["disabled"]
            assert end["view"]["objects"][0]["holder"]=="3"
        if c=="D":
            assert not any(o["name"]=="manage_combat_schedule" for r in x["calls"] for o in r["ops"])
            assert "第 1 轮过去" in x['steps'][1]['view']['history'][-1]['text']
            assert x["steps"][1]["view"]["round"]==1
        for r,u in zip(x["calls"],x["usage"]):
            assert u["status"]=="returned" and u["input_tokens"]==r["hit"]+r["miss"]
            r.update(u)
            if r["stage"]=="setup":
                msg=json.loads(db.execute("select value from evidence where slot=?",("request_"+r["slot"],)).fetchone()[0])["messages"]
                assert not any(m["role"]=="tool" for m in msg)
for x in cases:audit(x)
allrows=[r for x in cases for r in x["calls"]]
stats=metrics(allrows)
bad=sum(status(r).count("rejected") for r in allrows)
blank=sum(not r["ops"] for r in allrows)
print(stats,bad,blank)

def row(x):
    c=x["code"]
    last=x['steps'][-1]['view']
    rows=x["calls"]
    n,i,o,h,p=metrics(rows)
    return f'<tr><td>{link(c,labels[c]+" ↗")}</td><td>{last["round"]}</td><td>{len(last["rolls"])}</td><td>{n}</td><td>{i:,}</td><td>{o:,}</td><td>{i-h:,}</td><td>{p:.2f}%</td><td>{max(r["input_tokens"] for r in rows):,}</td></tr>'
def finding(key,head,text):
    return f'<a class="finding" href="#{key}"><small>{key}　查看原始记录 ↗</small><h3>{head}</h3><p>{text}</p></a>'
def home():
    n,i,o,h,p=stats
    page='<section id="home"><div class="eyebrow">CHG463　/　0.15.3　/　2026.12.16</div><h1>四场冲突，从开场到散场</h1><p>四场都走到了程序确认的结束状态。重新读取后，版本、人物、正文、物品和骰点均与结束时一致。酒馆的红绸、车站的门和渡口的计时，仍有值得核对的地方。</p>'
    page+='<div class="stats">'+metric("4 / 4","冲突结束并回读一致")+metric(n,"真实模型请求")+metric(f"{p:.2f}%","输入缓存命中率")+metric(f"{i-h:,}","未命中输入 tokens")+'</div>'
    page+='<div class="wide"><table><thead><tr><th>回放</th><th>结束轮号</th><th>骰点记录</th><th>请求</th><th>输入</th><th>输出</th><th>未命中</th><th>命中率</th><th>峰值输入</th></tr></thead><tbody>'+''.join(row(x) for x in cases)+f'<tr><td>合计</td><td>—</td><td>50</td><td>{n}</td><td>{i:,}</td><td>{o:,}</td><td>{i-h:,}</td><td>{p:.2f}%</td><td>68,993</td></tr></tbody></table></div>'
    page+=f'<small>按供应商统计，缓存命中 {h:,} ÷ 全部输入 {i:,}。命中量仍计入输入。峰值为单次请求。结束轮号包含进入新轮次才收尾的情况。总计 4 次加载、145 次导演请求，{bad} 次工具调用被拒，{blank} 次回复没有调用工具。全部继续推进。</small>'
    page+='<h3>建议先看的四处记录</h3><div class="findings">'
    page+=finding("B-7","到手的红绸，下一轮才登记","已登记物品的转移已验证。吧台上的红绸只有场景描述，无法直接转移。导演在错误的行动时机补登记三次，最后一次检定结算时才成功。")
    page+=finding("D-2","说过了一轮，程序仍在原地","首轮交涉没有提交完成行动。后来在约定时间开闸，但全场没有调用定时工具。可对照 D-11。")
    page+=finding("C-10","关在门后的人还会行动吗","小田仍在行动顺序中，导演给他安排了隔门敲门和喊话。需要讨论完全隔离时，是否仍为这种表演保留行动机会。")
    page+=finding("A-6","两次交接，一本账","开场争夺成功，账本交给林岚。第二轮她主动认输，把原件交回看守。物品修订次数为 2。")
    page+='</div><h3>范围与复现</h3>'
    page+='<p>四份合成剧情交接，真实加载 Agent 和战斗导演，隔离 HTTP 接口、SQLite、Node 流程和程序随机掷骰。测试者根据每次局面用自然语言作答，确认卡自动确认。未连接原房或主线，未做原生界面试玩。每案仅一场，所有结论限于本次运行。</p><p>酒馆场第 5 步已落盘，测试脚本替换本地快照时 Windows 拒绝文件访问。保留原库，使用独立副本和新测试凭据恢复。比对版本、历史、物品、人物、轮号、骰点和调用数后，从第 6 步继续。没有重放已有操作。此中断发生在报告写入环节。</p></section>'
    return page
def trace(r):
    stage={"setup":"加载","action":"导演"}[r["stage"]]
    who=r["before"].get("actor") or r["before"].get("kind")
    heading=" + ".join(o["name"] for o in r["ops"]) or "未调用工具"
    warn="rejected" in status(r) or not r["ops"]
    data=[dict(工具=o["name"],参数=o["args"],回执=o.get("feedback") or ("加载成功" if stage=="加载" else "未记录")) for o in r["ops"]]
    info=f'#{r["index"]:02}　{stage} · {who}　{heading}　｜　输入 {r["input_tokens"]:,}　命中 {r["hit"]:,}　输出 {r["output_tokens"]:,}　{r["seconds"]} 秒'
    return '<div class="'+('warn' if warn else 'call')+'">'+detail(('退回或未提交 · ' if warn else '')+info,data)+'</div>'
def case(x):
    c=x["code"]
    rows=x["calls"]
    n,i,o,h,p=metrics(rows)
    final=x["steps"][-1]["view"]
    page=f'<section hidden id="{c}"><div class="eyebrow">CASE {c}　/　{themes[c]}　/　结束轮号 {final["round"]}</div><h2>{x["packet"]["location"]} · {labels[c]}</h2><p>{notes[c]}</p>'
    page+='<div class="stats">'+metric(n,"模型请求")+metric(f"{i:,}","输入 tokens")+metric(f"{o:,}","输出 tokens")+metric(f"{p:.2f}%","输入缓存命中率")+'</div>'
    page+='<div class="bar">'+link('home','← 总览')+''.join(link(f"{c}-{j}",str(j).zfill(2)) for j in range(1,len(x['steps'])+1))+'</div>'
    page+=detail("模拟剧情导演交接全文",x["packet"])
    page+='<p>行动顺序　'+' → '.join(x['steps'][0]['state']['order'])+'</p>'
    last=events=dice=0
    for j,t in enumerate(x["steps"],1):
        v=t["view"]
        s=t["state"]
        here=[r for r in rows if r["step"]==j]
        assert here
        round1=here[0]["before"].get("round")
        def display(k):return "加载" if k is None else "轮前" if k==0 else f"第 {k} 轮"
        a,b=display(round1),display(v["round"])
        title=a+(" → "+b if a!=b else "")
        cmd={"story":"剧情交接","message":"玩家发言","confirm":"确认掷骰"}[t["action"]]
        page+=f'<article id="{c}-{j}"><div class="eyebrow">{c}-{j}　/　{title}　/　{cmd}</div>'
        if (c,j) in pins:page+='<div class="notice">'+pins[c,j]+'</div>'
        if j==1:page+='<h4>进入战斗前的玩家原话</h4><p>'+esc(x['packet']['player_message'])+'</p>'
        for m in v["history"][last:]:
            role="玩家" if m["role"]=="player" else "主持"
            page+=f'<h4 class="{m["role"]}">{role}</h4><p>{prose(m["text"])}</p>'
        last=len(v["history"])
        if len(s["events"])>events:
            page+='<div class="ledger"><small>新增程序记录</small>'+''.join('<p>'+esc(msg)+'</p>' for msg in s["events"][events:])+'</div>'
        events=len(s['events'])
        if len(v['rolls'])>dice:
            page+=detail("本步投骰与修正 · "+str(len(v['rolls'])-dice)+" 条",v["rolls"][dice:])
        dice=len(v['rolls'])
        if v.get("confirmation"):page+=detail("本步结束时的确认卡",{k:v for k,v in v['confirmation'].items() if k!="ref"})
        who={z["id"]:z["name"] for z in v["actors"]}
        items=[z["name"]+" → "+who.get(z["holder"],"无人持有") for z in v["objects"]]
        page+='<h4>本步存档</h4><p>'+esc(v["decision"])+'　·　已登记物品　'+esc('，'.join(items) or '无')+'</p>'
        page+=detail("人物与行动状态",dict(已行动=s["spent"],暂不参战=s["disabled"],人物=[{k:a.get(k) for k in ("id","name","condition","status","can_participate")} for a in v["actors"]]))
        page+=f'<h4>本步请求 · {len(here)} 次</h4>'+''.join(trace(r) for r in here)+'</article>'
    return page+'<div class="end">'+link("home","返回总览 ↑")+'</div></section>'

style=(base/"CHG458_战斗场景加载十二案.html").read_text("utf8").split("<style>")[1].split("</style>")[0]
style+="""
a{color:var(--teal);text-decoration:none}a:hover{text-decoration:underline}nav a{display:block;padding:10px 12px;border-radius:6px;color:#d4dfec;white-space:nowrap}nav a.on{background:#173439;color:var(--teal)}.bar{position:sticky;top:0;z-index:2;background:#0a1119f5;padding:12px 0;display:flex;gap:5px;overflow:auto}.bar a{padding:6px 9px;font:14px/1.6 Consolas,monospace;white-space:nowrap;border:1px solid var(--line);border-radius:4px}.bar a.on{background:#264440;color:white}article{margin:22px 0;scroll-margin-top:68px}article .keeper{color:var(--teal)}article .player,.warn summary,.notice{color:var(--amber)}.ledger{background:#09151d;padding:14px;border-radius:6px;margin:15px 0}.ledger p{margin:5px 0;font-size:14px}.finding{border:1px solid var(--line);border-radius:9px;background:var(--surface);padding:20px}.finding:hover{text-decoration:none;border-color:var(--teal)}.finding h3{margin:6px 0}.findings{grid-template-columns:repeat(auto-fit,minmax(min(100%,345px),1fr))}summary,pre,.notice{overflow-wrap:anywhere;white-space:pre-wrap;word-break:break-word}strong{color:#f1efdd}.stat strong{font-size:clamp(19px,2.1vw,32px)}td:nth-child(n+2){font-variant-numeric:tabular-nums}details[open]{max-width:100%}html{scroll-padding-top:0}
@media(max-width:850px){nav{display:flex;overflow:auto}section{padding-top:16px}article{padding:13px}aside{position:static}nav a{padding:8px}aside small{display:none}h2{font-size:26px}}
"""
js="""
const ids=['home','A','B','C','D'];
function route(){
 let key=location.hash.slice(1), id=key.split('-')[0];
 if(!ids.includes(id))id='home';
 document.querySelectorAll("section").forEach(s=>s.hidden=s.id!==id);
 document.querySelectorAll("nav a,.bar a").forEach(a=>a.classList.toggle("on",a.hash.slice(1)===(a.closest("nav")?id:key)));
 const part=document.getElementById(key);
 if(part&&part.tagName==="ARTICLE")part.scrollIntoView({block:'start'});else window.scrollTo(0,0);
}
window.addEventListener('hashchange',route);
document.addEventListener('keydown',e=>{
 if(e.altKey||e.metaKey||e.ctrlKey)return;
 const id=document.querySelector("section:not([hidden])").id;
 if(e.key==='0')location.hash='home';
 if(['ArrowRight','ArrowLeft'].includes(e.key)){e.preventDefault();location.hash=ids[(ids.indexOf(id)+(e.key==='ArrowRight'?1:-1)+ids.length)%ids.length]}
});
route();
"""
nav=link("home","00　测试总览")+''.join(link(c,c+"　 "+labels[c]) for c in "ABCD")
html='<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>完整战斗四场 · CHG463</title><style>'+style+'</style></head><body><main><aside><div class="brand"><span>COC　/　LAB 03</span>战斗全过程</div><nav>'+nav+'</nav><small>← → 切换场次　0 总览<br>场次顶部数字跳到对应步骤<br>展开请求查看工具参数和回执</small></aside>'+home()+''.join(case(x) for x in cases)+'</main><script>'+js+'</script></body></html>'
assert not re.search(r'reasoning_content|Bearer |api[_-]?key|[A-Z]:\\\\Users|<script src=',html,re.I)
target=base/"CHG463_完整战斗四场.html"
target.write_text(html,"utf8")
print(target.name,len(html))
