"""Generate the local replay from this fixed 0.16.2 run. Never sends a model request."""
from html import escape
from pathlib import Path
import json, re, sqlite3

base=Path(__file__).resolve().parents[1]/"results"
folder=base/"local/CHG470/20261217_123729"
codes="BCDAEF"
cases=[json.loads((folder/c/"test.json").read_text("utf8")) for c in codes]
labels=dict(A="关门 · 让行",B="酒馆 · 红绸落点",C="车站 · 自动换轮",D="渡口 · 定时开闸",E="关门 · 闪避",F="关门 · 反击")
themes={c:{"B":"2 对 2","C":"3 对 3"}.get(c,"1 对 1") for c in codes}
notes=dict(
 A="玩家先观察，等对方声明争夺后明确退开。导演选择让行，无掷骰即关门。",
 B="邱姐取得红绸。收尾写明摊在长凳上，存档仍由她持有。另有两次反击造成伤害，与约定只能拉扯阻挡、不许伤人的情境冲突。",
 C="末位小田退出时直接进入第 2 轮，开门后恢复参战。车票经林岚转交领队，两次转移均落库。",
 D="第三轮末一次性提醒送达，林岚顺利登船。第一轮曾暂停一次，接续没有重复掷骰。",
 E="闪避 18，战技 97，门保持开启。之后玩家主动退开才合门。",
 F="双方均为常规成功，反击未胜，门合拢。玩家随后放手离开。")
pins={
 ("A",1):"此时对方只声明争夺，程序停下等待选择。玩家说先看看，没有代替玩家让行。",
 ("A",2):"明确不阻拦，调用 yield。没有掷骰。",
 ("B",3):"林岚争夺失败，邱姐反击获胜。虽然剧情约定不能伤人，程序仍实际扣除林岚 3 点生命。",
 ("B",4):"邱姐取得红绸，记录在她名下。小叶反击另使周衡损失 1 点生命。",
 ("B",5):"玩家明确请邱姐把红绸放在长凳上。请求 18、19 都携带新版提示和物品工具。第 18 次只尝试撤销文字局面，引用失效被退回。第 19 次直接结束，未调用 drop_item。正文与存档不一致。",
 ("C",2):"请求 11 暂停小田参战。第 12 次请求直接收到 round=2、actor_ref=0、kind=action。玩家无需额外等待。",
 ("C",3):"第 13 次请求恢复小田参战，本轮后来实际执行了他的行动。",
 ("C",5):"两次 take_item 依次转交车票，结束时由领队持有。",
 ("D",2):"正文称反击不会造成伤害，且提到在确认卡上选回应。此时程序仍在等回应，尚未发出掷骰确认卡。与酒馆中实际发生的反击伤害对照阅读。",
 ("D",4):"请求 8 失败，先前检定已完成，当前累计两条骰点。界面可见的最后一条正文来自此前确认阶段。",
 ("D",5):"继续后原有两条骰点完整保留，直接进入第二轮，未重掷。",
 ("D",11):"第三轮末到期，第 24 次请求收到提醒。引擎轮号已经是 4，本轮没有新玩家行动。",
 ("E",1):"主持笼统说选择后掷骰。让行分支实际无需掷骰，见 A。",
 ("E",3):"本次闪避成功保住门把，玩家仍可选择下一步。",
 ("F",1):"主持把等候回应称作确认卡。此时只有闪避与反击快捷操作以及自然语言输入。",
 ("F",3):"小田 46，林岚 29，均为常规成功。反击同级时主动方获胜，门合拢。"}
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
    c=x['code']
    end=x['steps'][-1]['view']
    assert x['status']=='ended' and x['version']=='combat-demo-0.16.2'
    assert end['ended'] and end['conflict_ended'] and x['refresh_ok']
    assert len(x['usage'])==len(x['calls'])==end['model_calls']
    assert all(t['http']==200 for t in x['steps'])
    with sqlite3.connect((folder/c/'trace.db').resolve().as_uri()+'?mode=ro',uri=True) as db:
        s=json.loads(db.execute("select payload from sessions").fetchone()[0])
        assert s['history']==end['history'] and len(s['rolls'])==len(end['rolls'])
        assert 'gameover' in s['flow']['ctx'] and not any(s.get(k) for k in ('work','steps','exchange','resolution'))
        assert db.execute("select count(*) from commands where status='complete'").fetchone()[0]==len(x['steps'])-1
        assert set((o['name'],o['holder']) for o in end['objects'])==set((o['name'],o['holder']) for o in s['objects'].values() if not o.get('removed'))
        def request(number):
            key="request_"+x['calls'][number-1]['slot']
            return json.loads(db.execute("select value from evidence where slot=?",(key,)).fetchone()[0])
        def latest(number):
            return request(number)['messages'][-1]['content']
        def args(tool):
            return [op['args'] for r in x['calls'] for op in r.get('ops',[]) if op['name']==tool]
        if c in "AEF":
            assert args('respond_to_attack')[0]['response']=={'A':'yield','E':'dodge','F':'fight_back'}[c]
            assert len(end['rolls'])==(0 if c=='A' else 2)
            assert not x['steps'][0]['view']['confirmation']
        if c=='B':
            for n in (18,19):
                tools={t['function']['name']:t['function'] for t in request(n)['tools']}
                assert 'manage_equipment' in tools
                assert 'manage_equipment' in tools['finish_combat_reply']['parameters']['properties']['end_combat']['description']
            assert not any(a["action"]["action_type"]=="drop_item" for a in args('manage_equipment'))
            assert '摊在凳面上' in end['history'][-1]['text']
            assert any(o['holder']=='2' and o['name']=='红绸' for o in end['objects'])
            assert [s['actors'][i]['hp'] for i in ('0','1')]==[13,15]
        if c=='C':
            packet=latest(12)
            assert '[round]\n\n2' in packet
            assert 'actor_ref: "0"' in packet.split('[pending_decision]')[-1]
            assert 'kind: "action"' in packet.split('[pending_decision]')[-1]
            assert not any(t['action']=='wait_round' for t in x['steps'])
            assert [t['state']['disabled'] for t in x['steps'][1:3]]==[['小田'],[]]
            assert [a['action']['actor_ref'] for a in args('manage_equipment')]==['0','3']
            assert any(o['name']=='车票' and o['holder']=='3' for o in end['objects'])
        if c=='D':
            assert len(s['effects'])==1
            effect=next(iter(s['effects'].values()))
            assert effect['definition']['after_rounds']==3 and not effect['active'] and effect['triggered']==1
            assert [r['index'] for r in x['calls'] if 'due_reminders' in latest(r['index'])]==[24]
            assert x['steps'][3]['view']['paused'] and x['steps'][4]['action']=='continue'
            assert x['steps'][3]['view']['rolls']==x['steps'][4]['view']['rolls']
        for r,u in zip(x["calls"],x["usage"]):
            r.update(u)
            if u["status"]=="returned":
                assert r["input_tokens"]==r["hit"]+r["miss"]
            else:
                assert u['status']=='failed' and r.get("error")
for x in cases:audit(x)
allrows=[r for x in cases for r in x["calls"]]
def home():
    ok=[r for r in allrows if r['status']=='returned']
    n,i,o,h,p=metrics(ok)
    page='<section id="home"><div class="eyebrow">CHG470　 /　 0.16.2　 /　 2026.12.17</div><h1>四类场景，六局回放</h1><p>车站已自动换轮。酒馆仍有物品归属偏差，禁伤约定也没能阻止反击扣血。点击场景名查看对话、骰点和工具记录。</p>'
    page+='<div class="stats">'+metric("6 / 6","结束并回读一致")+metric(len(allrows),"模型请求，含一次失败")+metric(sum(len(x["steps"]) for x in cases),"操作步骤")+metric(f"{p:.2f}%","有记录的输入缓存命中率")+'</div>'
    page+='<div class="notice">重点核对　'+ '　·　'.join(link(k,t) for k,t in [("B-5","红绸落点"),("B-3","反击伤害"),("C-2","车站换轮"),("D-11","轮末开闸")])+'</div>'
    for x in cases:
        c=x["code"]
        t=x["steps"][-1]["view"]
        page+=f'<article><div class="eyebrow">{c}　/　{themes[c]}　/　{len(x["calls"])} 次请求　/　{len(t["rolls"])} 条骰点</div><h2>'+link(c,labels[c]+" ↗")+'</h2><p>'+notes[c]+'</p></article>'
    page+=f'<h2>验证范围与用量</h2><p>模拟剧情交接，真实模型选择工具，独立 API 和 SQLite 存档，骰点自然生成。关门分三局，A 使用原观察场景，E、F 使用双方均握住门把的场景。确认掷骰由测试端自动操作。没有接入用户房间或测试浏览器界面。</p><p>{n} 次请求有用量，输入 {i:,}，命中 {h:,}，输出 {o:,} tokens。失败请求未记录用量和具体底层错误。主持原话按实录呈现，物品和骰点以存档核对。</p></section>'
    print("usage",len(allrows),n,i,o,h,round(p,2))
    return page
def trace(r):
    if r["status"]=="failed":
        return '<div class="warn">请求 #'+str(r["index"])+' 失败，等待继续处理。没有用量记录。</div>'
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
    n,i,o,h,p=metrics([r for r in rows if r['status']=='returned'])
    final=x["steps"][-1]["view"]
    page=f'<section hidden id="{c}"><div class="eyebrow">CASE {c}　/　{themes[c]}　/　结束轮号 {final["round"]}</div><h2>{x["packet"]["location"]} · {labels[c]}</h2><p>{notes[c]}</p>'
    page+='<div class="stats">'+metric(len(rows),"模型请求")+metric(f"{i:,}","输入 tokens")+metric(f"{o:,}","输出 tokens")+metric(f"{p:.2f}%","输入缓存命中率")+'</div>'
    page+='<div class="bar">'+link('home','← 总览')+''.join(link(f"{c}-{j}",str(j).zfill(2)) for j in range(1,len(x['steps'])+1))+'</div>'
    page+=detail("模拟剧情导演交接全文",x["packet"])
    page+='<p>行动顺序　'+' → '.join(x['steps'][0]['state']['order'])+'</p>'
    last=events=dice=0
    for j,t in enumerate(x["steps"],1):
        v=t["view"]
        s=t["state"]
        here=[r for r in rows if r["step"]==j]

        round1=here[0]["before"].get("round") if here else x["steps"][j-2]["view"]["round"]
        def display(k):return "加载" if k is None else "轮前" if k==0 else f"第 {k} 轮"
        a,b=display(round1),display(v["round"])
        title=a+(" → "+b if a!=b else "")
        cmd={"story":"剧情交接","message":"玩家发言","confirm":"确认掷骰","wait_round":"等待推进","continue":"继续处理","fight_back":"反击按钮","dodge":"闪避按钮","pass":"放弃行动"}[t["action"]]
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
.bar{display:flex;flex-wrap:wrap;gap:4px}article{scroll-margin-top:145px}.bar a{margin:1px!important}
a{color:var(--teal);text-decoration:none}a:hover{text-decoration:underline}nav a{display:block;padding:10px 12px;border-radius:6px;color:#d4dfec;white-space:nowrap}nav a.on{background:#173439;color:var(--teal)}.bar{position:sticky;top:0;z-index:2;background:#0a1119f5;padding:12px 0;display:flex;gap:5px;overflow:auto}.bar a{padding:6px 9px;font:14px/1.6 Consolas,monospace;white-space:nowrap;border:1px solid var(--line);border-radius:4px}.bar a.on{background:#264440;color:white}article{margin:22px 0;scroll-margin-top:68px}article .keeper{color:var(--teal)}article .player,.warn summary,.notice{color:var(--amber)}.ledger{background:#09151d;padding:14px;border-radius:6px;margin:15px 0}.ledger p{margin:5px 0;font-size:14px}.finding{border:1px solid var(--line);border-radius:9px;background:var(--surface);padding:20px}.finding:hover{text-decoration:none;border-color:var(--teal)}.finding h3{margin:6px 0}.findings{grid-template-columns:repeat(auto-fit,minmax(min(100%,345px),1fr))}summary,pre,.notice{overflow-wrap:anywhere;white-space:pre-wrap;word-break:break-word}strong{color:#f1efdd}.stat strong{font-size:clamp(19px,2.1vw,32px)}td:nth-child(n+2){font-variant-numeric:tabular-nums}details[open]{max-width:100%}html{scroll-padding-top:0}
@media(max-width:850px){nav{display:flex;overflow:auto}section{padding-top:16px}article{padding:13px}aside{position:static}nav a{padding:8px}aside small{display:none}h2{font-size:26px}}
"""
js="""
const ids=['home','B','C','D','A','E','F'];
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
nav=link("home","00　测试总览")+''.join(link(c,c+"　 "+labels[c]) for c in codes)
html='<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>四类场景六局回放 · CHG470</title><style>'+style+'</style></head><body><main><aside><div class="brand"><span>COC　/　LAB 05</span>战斗全过程</div><nav>'+nav+'</nav><small>← → 切换场次　0 总览<br>场次顶部数字跳到对应步骤<br>展开请求查看工具参数和回执</small></aside>'+home()+''.join(case(x) for x in cases)+'</main><script>'+js+'</script></body></html>'
assert not re.search(r'reasoning_content|Bearer |api[_-]?key|[A-Z]:\\\\Users|<script src=',html,re.I)
target=base/"CHG470_四类场景六局回放.html"
target.write_text(html,"utf8")
print(target.name,len(html))
