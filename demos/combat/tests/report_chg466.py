"""Generate the local replay from this fixed 0.16.0 run. Never sends a model request."""
from html import escape
from pathlib import Path
import json, re, sqlite3

base=Path(__file__).resolve().parents[1]/"results"
folder=base/"local/CHG466/20261216_174158"
codes="ABCDL"
cases=[json.loads((folder/c/"test.json").read_text("utf8")) for c in codes]
labels=dict(A="关门与让行",B="酒馆夺绸",C="车站争票",D="三轮开闸",L="十五轮演出")
themes=dict(A="1 对 1",B="2 对 2",C="3 对 3",D="1 对 1",L="1 对 1")
notes=dict(A="玩家只想看对方做什么。导演先交还选择，再根据明确让行合上门，全程零骰。",B="检定后登记红绸，中途让行转交邱姐，林岚一方认输。收尾文字出现落点偏差。",C="门外扣锁、暂停参战、开门恢复，再由沈宁把票交给领队。第 1 轮末需要等待一次才真正推进。",D="第三轮末提醒触发，开闸后上船。下一轮号是 4，没有第 4 轮玩家行动。",L="第 3、8、15 轮末分别换灯、恢复和敲铃。两次请求失败均从原进度继续。最后一轮林岚抢到手帕并闪避成功。结束时程序轮号 16，没有第 16 轮人物行动。")
pins={
 ("A",1):"此处在等待回应，尚未生成掷骰确认卡。实际可用闪避、反击快捷键，或用文字说明让行。主持提到的确认卡不准确。",
 ("B",3):"前一步只有厚桌布，本步确认后首次登记红绸。",
 ("B",10):"林岚让出红绸，物品记录改为邱姐持有。",
 ("B",11):"正文说红绸在凳上、桌布在吧台，程序仍记作邱姐和林岚持有。胜负没有因此改变。",
 ("C",2):"小田在本轮最后一个行动位置被暂停参战。此刻其他人都已行动完，程序仍待显式等待，正文却提前宣布第 2 轮。阿洛反击造成周衡损失 2 点生命。",
 ("C",3):"实际发出等待指令后才进入第 2 轮。本步没有请求模型。",
 ("C",4):"打开搭扣，小田恢复行动。",
 ("D",4):"第三轮末触发唯一提醒，导演在第 11 次请求收到，随后结束。",
 ("L",7):"第 18 次请求失败。玩家原话已保存，当前共有 2 条骰点。",
 ("L",8):"接续只生成确认卡，仍有 2 条骰点。下一步玩家确认后增加至 4 条。",
 ("L",20):"第 58 次请求失败前，本次检定已经结算，累计 8 条骰点。",
 ("L",21):"继续处理，进入第 15 轮，原 8 条骰点原样保留。",
 ("L",25):"第 15 轮的双方行动已完成。第 70 次请求收到终场提醒，主持宣布林岚获胜。"}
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
    assert x['status']=='ended' and x['version']=='combat-demo-0.16.0'
    assert end['ended'] and end['conflict_ended'] and x['refresh_ok']
    assert len(x['usage'])==len(x['calls'])==end['model_calls']
    assert all(t['http']==200 for t in x['steps'])
    with sqlite3.connect((folder/c/'trace.db').resolve().as_uri()+'?mode=ro',uri=True) as db:
        s=json.loads(db.execute("select payload from sessions").fetchone()[0])
        assert s['history']==end['history'] and len(s['rolls'])==len(end['rolls'])
        assert 'gameover' in s['flow']['ctx'] and not any(s.get(k) for k in ('work','steps','exchange','resolution'))
        assert db.execute("select count(*) from commands where status='complete'").fetchone()[0]==len(x['steps'])-1
        assert set((o['name'],o['holder']) for o in end['objects'])==set((o['name'],o['holder']) for o in s['objects'].values() if not o.get('removed'))
        if c in 'DL':
            assert len(s['effects'])==(1 if c=='D' else 3)
            assert all(not e['active'] and e['triggered']==1 for e in s['effects'].values())
        if c=='L':
            for i in (6,19):
                a,b=x['steps'][i:i+2]
                assert a['view']['paused'] and b['action']=='continue' and b['view']['rolls']==a['view']['rolls']
                for t in (a,b):
                    assert [m["text"] for m in t["view"]["history"] if m["role"]=="player"]==[z["message"] for z in x["steps"][:x["steps"].index(t)+1] if z["action"]=="message"]
            assert {r['before'].get('round') for r in x['calls'] if r['before']['kind']=='action'}==set(range(1,16))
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
    page='<section id="home"><div class="eyebrow">CHG466　 /　 0.16.0　 /　 2026.12.16</div><h1>五场战斗，从交接到散场</h1><p>真实加载与行动导演 · 独立 API · 自然掷骰 · 每场结束后重新读取状态</p>'
    page+='<div class="stats">'+metric("5 / 5","结束并回读一致")+metric(len(allrows),"模型请求，含两次失败")+metric("15 轮","最长对局")+metric(f"{p:.2f}%","有记录的输入缓存命中率")+'</div>'
    for x in cases:
        c=x["code"]
        t=x["steps"][-1]["view"]
        page+=f'<article><div class="eyebrow">{c}　/　{themes[c]}　/　{len(x["calls"])} 次请求　/　{len(t["rolls"])} 条骰点</div><h2>'+link(c,labels[c]+" ↗")+'</h2><p>'+notes[c]+'</p></article>'
    page+='<h2>值得回看</h2>'
    for k in [('B',11),('C',2),('A',1),('L',7),('L',20)]:
        page+='<p>'+link('%s-%s'%k,'定位 %s-%s'%k)+'　'+pins[k]+'</p>'
    page+=f'<h2>用量与范围</h2><p>共 47 步，自动确认掷骰。{n} 次请求有用量，输入 {i:,}，缓存命中 {h:,}，输出 {o:,} tokens。峰值 {max(r["input_tokens"] for r in ok):,}，未触及 96K 压缩阈值。两次失败没有用量记录，无法从保存的通用错误判定具体原因。</p><p>模拟剧情交接，真实模型主持。未接入用户房间或浏览器。统计包含加载、行动、退回与接续。场次内保留主持原文，状态和骰点来自程序。关门和渡口各有一次未提交工具，酒馆和剧院各有一次提前提交下一行动被退回，均自动恢复。</p></section>'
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
    page+='<div class="stats">'+metric(n,"模型请求")+metric(f"{i:,}","输入 tokens")+metric(f"{o:,}","输出 tokens")+metric(f"{p:.2f}%","输入缓存命中率")+'</div>'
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
        cmd={"story":"剧情交接","message":"玩家发言","confirm":"确认掷骰","wait_round":"等待推进","continue":"继续处理","dodge":"闪避按钮","pass":"放弃行动"}[t["action"]]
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
const ids=['home','A','B','C','D','L'];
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
html='<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>五场战斗回放 · CHG466</title><style>'+style+'</style></head><body><main><aside><div class="brand"><span>COC　/　LAB 04</span>战斗全过程</div><nav>'+nav+'</nav><small>← → 切换场次　0 总览<br>场次顶部数字跳到对应步骤<br>展开请求查看工具参数和回执</small></aside>'+home()+''.join(case(x) for x in cases)+'</main><script>'+js+'</script></body></html>'
assert not re.search(r'reasoning_content|Bearer |api[_-]?key|[A-Z]:\\\\Users|<script src=',html,re.I)
target=base/"CHG466_五场战斗回放.html"
target.write_text(html,"utf8")
print(target.name,len(html))
