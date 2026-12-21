"""Offline review for the 14 immutable CHG461 fixtures. No provider calls."""
import json,sqlite3,re
from html import escape as e
from pathlib import Path

base=Path(__file__).resolve().parents[1]
folder=base/"results/local/CHG461/20261216_151607"
xs=[json.loads(p.read_text("utf8")) for p in sorted(folder.glob("O*/test.json"))]
assert len(xs)==14
PC,G,Z="林岚","夜班看守","周衡"
checklist={
"O01-1":"加载建议轮前行动，导演改判正常。看守在正式轮次先行动，暂停于玩家回应。",
"O01-2":"加载直接按正常顺序。导演曾试图替玩家先动，随后又过早结束回复。两次均被程序拒绝。看守正式行动后交回玩家。",
"O01-3":"导演纠正了多余的轮前提案。先由看守在正式第一轮行动，等待玩家回应。",
"O02-1":"看守没有分神。玩家有条件的打算未被当成已完成动作，按敏捷回到玩家。",
"O02-2":"未产生察觉卡或额外行动。看守继续持有账本，玩家先手。",
"O02-3":"第三次仍直接进入普通轮次。没有额外模型裁定或检定。",
"O03-1":"侦查通过，争夺尚未结算。正常进入第一轮，持有人不变。",
"O03-2":"侦查失败后看守争夺成功。正文与局面都写已夺走，存档仍是林岚。",
"O03-3":"未及时察觉，随后看守争夺失败。没有转手，林岚正常先动。",
"O04-1":"已知侦查成功被沿用，未再发起预判。历史 23 未作为本场新骰点写入。",
"O05-1":"林岚确认一次，成功后正文写拿到账本，存档仍归看守。第一轮尚未消耗。",
"O06-1":"两名 NPC 间的争夺自动实掷，未要求玩家代掷。正文写看守夺得账本，存档仍归周衡。",
"O07-1":"看守得手后，导演明确转移持有权并结束冲突。接口轮号仍为 1，但没有开放正式轮次行动，行动消耗为空。",
"O08-1":"首次判未察觉时多交了检定参数，程序退回后改正。只执行了一次争夺，交接、关门与离场均未执行。"
}
failed={"O03-2","O05-1","O06-1"}
assert set(x['code'] for x in xs)==set(checklist)
for i in range(3):
    group=xs[i*3:i*3+3]
    assert all(x['story']==group[0]['story'] and x['setup_input']==group[0]['setup_input'] for x in group)
def calls(x,name):
    return [op for r in x["calls"] for op in r["ops"] if op["name"]==name and op.get("feedback",{}).get("status") not in ("rejected","skipped")]
def box(head,txt):
    return '<article><h4>'+e(head)+'</h4><p>'+e(txt)+'</p></article>'
def fold(head,value):
    if not isinstance(value,str):value=json.dumps(value,indent=2,ensure_ascii=False)
    return '<details><summary>'+e(head)+'</summary><pre>'+e(value)+'</pre></details>'
def button(code,label):
    return f'<button data-jump="{code}">{label}</button>'
def stat(a,b):
    return f'<div class="stat"><strong>{a}</strong><span>{b}</span></div>'
def join(values):
    return '、'.join(values) or '无'
kind={"action":"正式行动","loading":"场景加载","assessment":"开场裁定","opening_action":"轮前行动","confirmation":"掷骰确认","resolution":"同步后果","response":"等待回应","ended":"已结束"}
def view_case(x):
    code=x["code"]
    n=int(code[1:3])
    story=x["story"]
    end=x["views"][-1]
    s=end["state"]
    initial=next(a['name'] for a in story['people'] if a['items'])
    holder,=s["holders"]
    saved=folder/code/'temp.db'
    with sqlite3.connect(saved.resolve().as_uri()+'?mode=ro',uri=True) as db:
        state=json.loads(db.execute("select payload from sessions").fetchone()[0])
        item,=state['objects'].values()
        assert item['name']=='账本' and state['actors'][item['holder']]['name']==holder
        assert state["flow"]["G"]["spent"]==[key for key,a in state['actors'].items() if a["name"] in s["spent"]]
        assert len(x["usage"])==len(x["calls"])==end["model_calls"]
        assert all(r["status"]=="returned" for r in x["usage"])
        assert not end["paused"] and "error" not in x
        for r in x["calls"]:
            if r["before"]["kind"]=="resolution":assert "manage_equipment" in r["tools"]
        if code in failed:
            assert item['revision']==0 and not calls(x,"manage_equipment")
            assert any("战技已生效的局面" in t and "账本" in t for t in s["events"])
    assert s["order"]==[a['name'] for a in sorted(story['people'],key=lambda a:-a['values']['敏捷'])]
    assert s["spent"]==([G] if code=="O01-2" else []) and s["round"]==1
    assert s["ended"]==(n==7) and not s["disabled"]
    assert s["kind"]==("ended" if n==7 else "response" if code in ("O01-1","O01-3") else "action")
    if n==1:
        if s["kind"]=="response":assert s["current"]==G and s["actor"]==PC
        else:assert s["actor"]==PC and s["spent"]==[G]
    elif n!=7:assert s["actor"]==PC
    d=s['dice']
    assert [a['value'] for a in d]=={"O03-1":[11],"O03-2":[88,11],"O03-3":[88,99],"O05-1":[11],"O06-1":[11],"O07-1":[11],"O08-1":[99]}.get(code,[])
    wins=[a["name"] for a in d if a["label"]=="开场战技" and a["passed"]]
    target=wins[0] if wins else initial
    assert (holder!=target)==(code in failed)
    assert len(x["views"])==(2 if n in (3,5) else 1)
    for v in x["views"]:
        if v["confirmation"]:assert not set(v["confirmation"]).intersection({"success","failure","on_success"})
    if n in (6,8):assert len(s['order'])==3
    if n==7:assert not end['allowed'] and item["revision"]==1 and calls(x,"manage_equipment")[0]["params"]["action"]["action_type"]=="take_item"
    if n==8:assert not calls(x,'manage_equipment') and not calls(x,'complete_action')
    plan,=calls(x,"submit_combat_setup")
    op=plan['params'].get('opening')
    assess=calls(x,"assess_opening")
    assert len(assess)<=1
    if n==3:assert assess[0]['params']['statistic']=='侦查' and d[0]['name']==PC
    if n in (4,7):assert not assess
    mode={"noticed":"沿用已察觉","unnoticed":"沿用未察觉"}.get(story.get("prior_notice"),"直接正常排序")
    if assess:mode={"normal":"裁定正常","check":"侦查判定","unnoticed":"判未察觉"}[assess[0]["params"]["decision"]]
    rolls=' → '.join(str(a["value"]) for a in d) or '—'
    verdict="归属不符" if code in failed else "符合"
    tag='<b class="'+('bad' if code in failed else 'ok')+'">'+verdict+'</b>'
    row='<tr><td>'+button(code,code+' ↗')+'</td><td>'+mode+'</td><td>'+rolls+'</td><td>'+kind[s["kind"]]+'</td><td>'+target+'</td><td>'+holder+'</td><td>'+tag+'</td></tr>'
    title=x["title"]
    start=f'<section id="{code}" hidden><div class="eyebrow">{code}　/　旧仓库　·　{len(x["calls"])} 次真实请求</div><h2>{title}</h2><p>{x["goal"]}</p>'
    start+='<div class="'+('notice' if code in failed else 'verdict')+'">'+tag+'　'+checklist[code]+'</div>'
    start+='<div class="stats">'+stat(initial,"最初持有")+stat(target,"按结算应持有")+stat(holder,"实际存档")+stat(item["revision"],"物品修订次数")+'</div>'
    result=box('玩家原话',story["player_message"])+box('批准事实 F',story['facts'])+box('玩家已见 P',story['reply'])
    result+=box('开场路径',('加载提出轮前动作' if op else '加载未提出轮前动作')+' → '+mode+' → '+kind[s["kind"]]+('。' if not assess else '。\n导演裁定依据：'+assess[0]['params']['reason']))
    result+=box("正式顺序与消耗","按敏捷排序　"+' → '.join(s['order'])+'\n已消耗行动　'+join(s['spent'])+'\n最终待办　'+end['decision'])
    result+=box("程序实掷记录",'\n'.join(f"{a['name']} · {a['label']}　{a['value']}　"+('成功' if a['passed'] else '失败') for a in d) or '本场没有新掷骰。')
    result+=box("存档中的事件",'\n'.join(s['events']) or '未写入新事件。')
    result+=fold("物品记录与人物编号",dict(物品=item,编号={k:v['name'] for k,v in state['actors'].items()},轮号=end['round'],已结束=s['ended'],行动消耗=s['spent']))
    player=''
    for v in x['views']:
        player+=box(v['step']+'　·　'+v['decision'],v["history"][-1]["text"])
        if v['confirmation']:player+=fold('当时的确认卡',{k:v['confirmation'][k] for k in v['confirmation'] if k!='ref'})
    if len(end['history'])==1:player+='<p>此处只有交接前已发布的 P。程序已直接交回玩家，未生成额外正文。</p>'
    trace=''
    for i,(r,u) in enumerate(zip(x['calls'],x['usage']),1):
        step=r["before"]
        trace+=f'<div class="turn"><h4>{i:02}　{kind[step["kind"]]}<small>{u["input_tokens"]:,} 入 / {u["output_tokens"]:,} 出　·　{r["duration"]} 秒</small></h4>'
        if "holders" in step:trace+='<p>本次调用前持有人　'+join(step["holders"])+'　·　已消耗　'+join(step["spent"])+'</p>'
        if not r['ops']: trace+='<p>本次没有工具调用，回复未发布，程序继续请求。</p>'
        for o in r["ops"]:
            fb=o.get("feedback",{})
            trace+=fold(o["name"]+"　·　"+fb.get("status","提交开场"),{"参数":o["params"],"回执摘要":fb} if fb else o["params"])
        trace+=fold("本次可用工具",r["tools"])+'</div>'
    raw=fold('剧情交接输入',story)
    for k,title in [('setup','加载 Agent'),('action','战斗导演')]:
        messages=x.get(k+'_input',[])
        if not messages:raw+='<p>直接轮到玩家，本次开场未请求战斗导演。</p>'
        for m in messages:raw+=fold(title+(' · 系统提示' if m['role']=='system' else ' · 首次请求正文'),m['content'])
    parts=[('判定与存档',result),('玩家所见',player),('完整工具参数',trace),('交接与首包',raw)]
    start+='<div class="tabs">'+''.join(f'<button data-tab="{i}">{title}</button>' for i,(title,v) in enumerate(parts))+'</div>'+''.join('<div class="panel" hidden>'+v+'</div>' for _,v in parts)
    return row,start+'<div class="end">'+button('home','← 返回总览')+button('O07-1' if code in failed else 'O03-2','查看对照组 →')+'</div></section>'
views=[view_case(x) for x in xs]
print("verified",len(views))

prev=(base/'results/CHG458_战斗场景加载十二案.html').read_text('utf8')
style=prev.split('<style>')[1].split('</style>')[0]+"""
b.bad{color:var(--amber)} b.ok{color:var(--teal)}
#home .findings{grid-template-columns:repeat(auto-fit,minmax(min(300px,100%),1fr))}
.findings h3{margin-top:8px}.findings button{display:block}.findings button:hover{border-color:var(--teal)}
nav button span{min-width:39px}nav button i{margin-left:8px}
"""
js=prev.split('<script>')[1].split('</script>')[0]
usage=[u for x in xs for u in x["usage"]]
total_in=sum(u["input_tokens"] for u in usage)
total_out=sum(u["output_tokens"] for u in usage)
assert (len(usage),total_in,total_out)==(54,518512,37734)
assert not any(x['version']!='combat-demo-0.15.2' for x in xs)
nav=button('home','<span>00</span> 测试总览')
short=['对峙中伸手','声东击西','注意力转移','已察觉','看守未察觉','NPC 间争夺','提前结束','动作与打算']
for x in xs:
    code=x['code']
    nav+=button(code,'<span>'+code+'</span>'+short[int(code[1:3])-1]+('<i></i>' if code in failed else ''))
page='''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>账本归谁 · 特殊开场十四场</title><style>'''+style+'''</style></head><body><main>
<aside><div class="brand"><span>COC　/　LAB 02</span>特殊开场测试</div><nav>'''+nav+'''</nav><small>← → 切换案例　0 总览<br>琥珀色圆点标出归属不符</small></aside>
<section id="home"><div class="eyebrow">CHG461　/　COMBAT DEMO 0.15.2　/　2026.12.16</div>
<h1>争夺结束后，账本在谁手里？</h1>
<p>旧仓库里的 8 种开场，共 14 场。所有场次都能交回玩家或结束冲突。四次成功夺取账本，三次出现了同一处偏差，正文说账本已经易手，存档里仍由原来的人持有。</p>
<div class="stats">'''+stat('14 / 14','到达决策点或结束')+stat('11 / 14','账本归属符合结算')+stat('1 / 4','夺取成功且存档已转手')+stat('54','真实模型请求')+'''</div>
<div class="findings">
<button data-jump="O03-2"><b class="bad">O03-2　·　归属不符 ↗</b><h3>看守夺走了账本，存档里仍是林岚</h3><p>林岚侦查失败，看守争夺成功。程序记下“战技已生效的局面”，导演随后直接提交了回复。物品修订次数仍为 0。</p></button>
<button data-jump="O07-1"><b class="ok">O07-1　·　归属一致 ↗</b><h3>取物完成后，冲突当场结束</h3><p>看守争夺成功，导演调用 manage_equipment 中的 take_item，再提交结束。物品修订次数变为 1，没人消耗正式行动。</p></button></div>
<h3>逐场核对</h3><p>点击编号查看每场的玩家原话、确认卡、实际回复、工具调用与存档。骰点按发生顺序排列，横线表示没有新增掷骰。</p>
<div class="wide"><table><thead><tr><th>场次</th><th>裁定路径</th><th>骰点</th><th>停止位置</th><th>应持有</th><th>存档持有</th><th>归属核对</th></tr></thead><tbody>'''+''.join(row for row,_ in views)+'''</tbody></table></div>
<h3>为什么会出现偏差</h3>
<p>四次成功后，导演都可以调用物品工具。三次异常覆盖看守夺走玩家的账本、玩家夺走看守的账本、看守夺走同伴的账本。三次都没有发起取物调用。程序接受了文字后果和最终回复，物品记录仍保持原样。</p>
<p>这些记录能定位少了哪一步。仅凭现有记录还无法确定导演是否把“局面已生效”理解成物品也已自动转移。</p>
<h3>轮前行动和正式行动</h3>
<p>O01 三次都按敏捷让看守先行动。其中两次加载时提出了额外的轮前行动，导演均改判正常。另一次程序退回了抢先替玩家行动和提前提交回复的请求，随后恢复正常顺序。</p>
<p>O03 使用相同的交接内容，三次都先检定侦查，分别覆盖察觉、未察觉且对方得手、未察觉且对方失手。O04 沿用了此前的成功记录。O08 只结算了已经发生的动作，未代替人物完成后续打算。</p>
<h3>验证范围</h3>
<p>合成剧情交接，前三组各跑三次，其余各一次。每场独立使用本地接口、SQLite 与 Node 流程。加载与导演请求均使用真实模型。测试指定骰点覆盖不同分支，由程序执行判定。遇到轮前确认卡时通过接口确认，到正式决策点或冲突结束即停。结果仅反映本批样本，未测试完整对局或原房界面。</p>
<small>加载 14 次 · 导演 40 次 · 输入 518,512 tokens · 输出 37,734 tokens · 4 次无工具回复和 3 次被拒提交均在本场内恢复。</small>
</section>'''+''.join(section for _,section in views)+'''</main><script>'''+js+'''</script></body></html>'''
assert not re.search(r'reasoning_content|Bearer |api[_-]?key|[A-Z]:\\\\Users|<script src=',page,re.I)
out=base/'results/CHG461_特殊开场十四场.html'
out.write_text(page,'utf8')
print(out.name,len(page))
