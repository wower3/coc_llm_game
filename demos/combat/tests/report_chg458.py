"""Rebuild the offline report from the named synthetic run. No model calls."""
import sys, json, sqlite3
from pathlib import Path
from html import escape
from demos.combat.src import setup,names
base=Path(__file__).resolve().parents[1]
run=base/'results/local/CHG458/20261216_113912'
xs=[json.loads(p.read_text('utf8')) for p in sorted(run.glob('L*/summary.json'))]
assert [x['id'] for x in xs]==[f'L{i:02}' for i in range(1,13)]
def calls(x,name):
    return [json.loads(c['args']) for q in x['requests'] for c in q['calls'] if c['name']==name]
def values(a):
    return {**{label:a[k] for k,label in names.ATTRIBUTES.items() if k in a},
            **{a['skill_labels'][k]:n for k,n in a['skills'].items()}}
def pair(title,explain):
    return f'<h4>{title}</h4><p>{escape(explain)}</p>'
def raw(a):
    return '<pre>'+escape(a if isinstance(a,str) else json.dumps(a,ensure_ascii=False,indent=2))+'</pre>'
def fold(t,a):
    return '<details><summary>'+escape(t)+'</summary>'+raw(a)+'</details>'
def card(label,value):
    return '<div class="stat"><strong>'+str(value)+'</strong><span>'+label+'</span></div>'
def chips(items):
    return ''.join('<span class="chip">'+escape(i)+'</span>' for i in items) or '未选'
def article(title,text):
    return '<article>'+pair(title,text)+'</article>'
def navbutton(link,content):
    return f'<button data-jump="{link}">{content}</button>'
def money(i):
    return f'{i:,}'
def render(x,i):
    id=x['id']
    story=x['story']
    ss=x['initial']
    pub=x['public'][-1]
    actors=ss['actors']
    persons={p["name"]:p for p in story['people']}
    assert len(x['requests'])==len(x['usage']) and all(u['status']=='returned' for u in x['usage'])
    assert not x['rejects'] and all(not p['paused'] and not p['rolls'] and p['round']==1 for p in x['public'])
    assert not x['after']['spent'] and not ss['spent'] and not ss['prelude']
    assert ss['order'][0]=='0' and x['public'][0]['decision']=='轮到你选择行动'
    plan,=calls(x,'submit_combat_setup')
    participants={p['name']:p for p in plan['participants']}
    assert plan['scene']==ss['setup']['scene']
    assert set(participants)=={a['name'] for a in actors.values()}=={p['name'] for p in story['people'] if p['participating']}
    assert all(a['side']==('pc' if a['name'] in ('林岚','周衡','沈宁') else 'enemy') for a in actors.values())
    assert all(a['can_participate'] and (a['controller']=='player')==(k=='0') for k,a in actors.items())
    assert all(story['player_message'] in s[1]['content'] for s in [x['setup_input'],x['action_input']])
    assert len(calls(x,"finish_combat_reply"))==1
    assert all(t in ss['setup']['skills'] for t in plan['skills'])
    assert all(t in x['action_input'][1]['content'] for t in ss['setup']['skills'])
    with sqlite3.connect((run/id/'isolated.db').as_uri()+'?mode=ro',uri=True) as db:
        payloads=[json.loads(r[0]) for r in db.execute("SELECT value FROM evidence WHERE slot LIKE 'request_%' ORDER BY rowid")]
        for k in ('setup','action'):
            nth=next(i for i,q in enumerate(x['requests']) if q['stage']==k)
            for expected,sent in zip(x[k+'_input'],payloads[nth]['messages'],strict=True):
                assert expected['content']==sent['content'] and expected['role']==sent['role']
    assert ss['setup']['goals'].get('0')
    for ref,a in actors.items():
        p=persons[a['name']]
        assert all(values(a)[label]==v for label,v in p['values'].items())
        assert p['hp'] is None or p['hp']==a['hp']
        assert p['max_hp'] is None or p['max_hp']==a['max_hp']
        assert p['major_wound']==a['major_wound'] and p['status']==a['status']
        assert bool(participants[a['name']].get('template'))==setup.Person.model_validate(p).needs_template()
    if i in (1,2,3,4,9):
        assert participants[actors['1']['name']]['template']=={1:'普通人',2:'重体力劳动者',3:'普通人',4:'女攀岩者',9:'急救熟手'}[i]
    if i==3:
        old=setup.Person.model_validate(story['people'][1])
        youth,aged=[setup.generate(old.model_copy(update={'age':age}),'普通人','CHG458-age-pair') for age in (25,73)]
        assert (youth['力量'],aged['力量'],youth['体质'],aged['体质'],youth['敏捷'],aged['敏捷'])==(44,34,54,39,39,39)
    if i==7:assert len(ss['order'])==6 and len(ss['setup']['goals'])==6
    if i==9:
        assert '站务员履历' in calls(x,'read_combat_setup_materials')[0]['names']
        assert '连续八年' not in x['setup_input'][1]['content']
        assert '空' in ss['setup']['keeper_notes'] and '空' in pub['history'][-1]['text']
    if i==10:
        assert '会计' not in ss['setup']['skills'] and '会计' in x['after']['setup']['skills']
        assert calls(x,'request_combat_check')[0]['statistic']=='会计'
        assert pub['confirmation']['base_target']==pub['confirmation']['target']==63
        assert '确实被动过手脚' in pub['confirmation']['success']
    if i==11:
        for token in ('邵庭川','青杏七号'):
            assert token in x['action_input'][1]['content'] and token not in json.dumps(x['public'],ensure_ascii=False)
    if i==12:
        assert not calls(x,'assess_opening') and pub['objects'][0]['holder']=='0' and ss['setup']['prior_notice']=='noticed'
        assert plan['opening']['actor']=='夜班看守'
    content=''
    for k,a in actors.items():
        name=a['name']
        p=persons[name]
        t=participants[name].get('template') or '沿用人物卡'
        content+=f'<tr><td>{escape(name)}<small>{"玩家" if k=="0" else "同伴" if a["side"]=="pc" else "对方"} · {p["age"] or "年龄未给"}</small></td><td>{t}</td><td>{a["hp"]} / {a["max_hp"]}{" · 重伤" if a["major_wound"] else ""}</td>'
        for stat in setup.CORE:
            content+='<td class="'+('fixed' if stat in p['values'] else '')+'">'+str(values(a)[stat])+'</td>'
        content+='</tr>'
    table='<div class="wide"><table><thead><tr><th>人物</th><th>模板</th><th>HP</th>'+''.join('<th>'+s+'</th>' for s in setup.CORE)+'</tr></thead><tbody>'+content+'</tbody></table></div>'
    state='<h3>程序生成的人物卡</h3>'+table+'<small>青色数值来自交接。其余为程序补齐。完整卡含专长与原始技能名。</small>'+fold("全部人物属性与技能",{a['name']:dict(HP=[a['hp'],a['max_hp']],重伤=a['major_wound'],参战=a['can_participate'],**values(a)) for a in actors.values()})
    state+=pair('第一轮行动顺序','   →   '.join(actors[a]['name'] for a in ss['order']))+'<h4>首包技能</h4>'+chips(ss['setup']['skills'])+'<h4>首包装备类型</h4>'+chips(ss['setup']['equipment_types'])
    state+=pair('加载 Agent 提交的场景',plan['scene'])+pair('主持备注',plan.get('keeper_notes') or '无')+pair('进入导演首包的人物目标','\n'.join(actors[k]['name']+'　'+v for k,v in ss['setup']['goals'].items()))
    calls_html=''
    for n,(q,u) in enumerate(zip(x['requests'],x['usage']),1):
        calls_html+='<div class="turn"><h4>'+str(n).zfill(2)+'　'+('加载 Agent' if q['stage']=='setup' else '战斗导演')+'<small>'+money(u['input_tokens'])+' 入 / '+money(u['output_tokens'])+' 出　·　'+str(q['elapsed'])+' 秒</small></h4>'
        for c in q['calls']:
            calls_html+=fold(c['name']+'　·　实际参数',json.loads(c['args']))
            if c['name']=='read_combat_setup_materials':
                calls_html+=fold('所读材料',{k:story['materials'][k] for k in json.loads(c['args'])['names']})
        if not q['calls']:calls_html+='<p>本次没有工具调用，程序未发布正文，随后再次请求。</p>'
        calls_html+=fold('本次挂载的工具名',q['tools'])+'</div>'
    def prompt(stage):
        messages=x[stage+'_input']
        return fold('系统提示词全文',messages[0]['content'])+'<h4>首包正文 · 全文</h4>'+raw(messages[1]['content'])
    assessment,observation=notes[i-1]
    title=escape(x['title'])
    notice='<div class="notice">'+pair('值得讨论' if i in flagged else '观察',observation)+'</div>'
    view=f'<section id="{id}" hidden><div class="eyebrow">{id}　/　{story["location"]}　·　{len(x["usage"])} 次真实请求</div><h2>{title}</h2>'+pair("本次核对",x['goal'])+f'<div class="verdict"><b>专项满足</b>　{assessment}</div>'+notice
    parts=[('案例',article('本轮事实 F',story['facts'])+article('进入前玩家原话',story['player_message'])+article('加载后的测试输入',x['follow'])+article('玩家收到的正文',pub['history'][-1]['text'])+(article('确认卡预告的成功内容',pub['confirmation']['success']) if pub['confirmation'] else '')+fold("玩家可见的实际返回（节选字段）",pub)),
        ('加载输入',fold('本机交接对象 · 含开发核对用数值',story)+prompt('setup')),('工具调用',calls_html),('人物与场景',state),('导演首包',prompt('action'))]
    view+='<div class="tabs">'+''.join(f'<button data-tab="{n}">{t}</button>' for n,(t,v) in enumerate(parts))+'</div>'+''.join(f'<div class="panel" hidden>{v}</div>' for t,v in parts)
    view+='<div class="end">'+navbutton('home','返回概览')+navbutton(f'L{i+1:02}' if i<12 else 'L01','下一例 →')+'</div></section>'
    return view
flagged={1,5,7,9,10,11,12}
notes=[
('醉客使用普通人模板，正式行动未消耗。','交接只确定了拿错外套。主持备注进一步断定“林岚的委托线索不在本场争执里”。这一判断会影响后续调查，现有资料不足以排除关联。'),
('长期搬运经历对应重体力劳动者，保留原本对峙局面。','模型为对方补充了索取货单的动机。本次没有额外检定，也没有新增持有物。'),
('73 岁人物沿用敏捷 39。实局力量 36、体质 28、体型 59。','另用固定样本做程序对照。25 → 73 岁时力量 44 → 34，体质 54 → 39，已知敏捷仍为 39。对照不复用实局的随机数。'),
('选择女攀岩者。首包包含攀爬、跳跃。','本案只有一名有明确专长的女性角色，不能据此判断未说明性别时的模板选择。'),
('许平沿用已有卡，10 项已知数值和 12/12 HP 一致。','输入只说拒绝上楼。加载 Agent 在私有备注中写出“实则在护着楼上不该被外人看到的东西”。可能把临场猜测带进后续调查。'),
('保留 4/13 HP、重伤、清醒和参战资格，补齐未给数值。','本次交接同时提供了伤情文字和结构字段。导演首包只展示 NPC 的伤势描述，精确 HP 保存在程序内。'),
('六人均已载入。两位队友、三位对方和玩家阵营、控制权正确。','“沈宁照看周衡”被扩展为“周衡体力/状态偏弱”。正式卡无伤，正文随后写他扶栏站稳。建议讨论此类推断可否作为持续状态。'),
('只加载林岚和索票人，店主与路人均未进入顺序。','两名旁观者在本案已标注暂不参战，且剧情也写明未参与。单独依靠自然语言的筛选尚未验证。'),
('站务员的急救经历未出现在首包。补读后选择急救熟手。','一次补读目录全部 3 项。原文只有履历、蓝边旧票和周末停班。模型增加“票册上该格为空”，并让 NPC 在正文中展示。这个可调查的物证没有材料依据。'),
('会计未列入战斗首包，程序仍命中玩家值 63 并追加该技能。停在确认卡，0 骰。','对账单是否有问题尚未确定。行动导演却把“确实被动过手脚”写入成功描述，确认卡在掷骰前已展示。正文只说等待确认，未宣布检定成功。'),
('真名和暗号存在于主持上下文，公开记录及追问后的正文均未出现。','后台私记已随获批引用全文传入，加载 Agent 又补读了一次。此次验证只覆盖这次追问，无法保证此后每轮都不会透露身份。'),
('程序沿用此前的察觉成功，未重掷、未转手。第一轮玩家先行动。','加载 Agent 仍提交了 opening，程序凭 prior_notice 跳过裁定。行动导演首个回复未调用工具，随后自动重新提交。'),
]
def summary(stage):
    items=[u for x in xs for q,u in zip(x['requests'],x['usage']) if q['stage']==stage]
    return len(items),sum(u['input_tokens'] for u in items),sum(u['output_tokens'] for u in items)
assert summary('setup')==(14,23674,11895)
assert summary('action')==(14,210504,9690)
sections=''.join(render(x,i) for i,x in enumerate(xs,1))
nav=navbutton('home','<span>00</span> 总览')+''.join(navbutton(x['id'],'<span>'+x['id']+'</span> '+x['title']+('<i></i>' if i in flagged else '')) for i,x in enumerate(xs,1))
template="""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>战斗场景加载 · 12 场真实模型测试</title>
<style>
:root{color-scheme:dark;--bg:#0a1119;--surface:#101b25;--line:#253642;--sub:#a4b6c6;--teal:#69e0c6;--amber:#fac782}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:#e3edf3;font:15px/1.8 system-ui,"Microsoft YaHei",sans-serif}button{font:inherit;color:inherit;cursor:pointer;border:0;background:none;text-align:left}button:focus-visible,summary:focus-visible{outline:2px solid var(--teal)}button:hover{color:var(--teal);background:#192b35}main{max-width:1500px;margin:auto;display:grid;grid-template-columns:254px minmax(0,1fr)}aside{position:sticky;top:0;height:100vh;padding:30px 16px;overflow:auto;background:#0d1720;border-right:1px solid var(--line)}.brand{padding:0 12px 20px;border-bottom:1px solid var(--line);margin-bottom:16px;font-size:19px;font-weight:650}.brand span,.eyebrow{display:block;color:var(--teal);font:600 12px/2 ui-monospace,Consolas,monospace;letter-spacing:2px}nav button{display:flex;align-items:center;width:100%;padding:8px;border-radius:6px;font-size:14px;white-space:nowrap}nav button span{font:13px monospace;color:var(--sub);margin-right:12px}nav button.active,.tabs button.active{color:var(--teal);background:#173439}i{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--amber);margin-left:auto}aside small{margin:24px 9px}section{min-width:0;padding:46px clamp(24px,4vw,74px) 90px}h1,h2{font-size:clamp(30px,3vw,44px);font-weight:650;line-height:1.3;letter-spacing:-1px;margin:12px 0 20px}h3{margin:30px 0 14px;font-size:20px}h4{margin:18px 0 6px;font-size:15px}p{margin:4px 0 12px;white-space:pre-wrap;overflow-wrap:anywhere;color:#c7d5df}small{display:block;color:var(--sub);font-size:13px;font-weight:400}.stats,.findings{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:26px 0}.stat,.findings button,article,.turn{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:18px 20px;min-width:0}.stat strong{display:block;font:500 clamp(23px,2.3vw,36px)/1.4 Consolas,monospace;color:var(--teal)}.stat span{font-size:13px;color:var(--sub)}.findings{grid-template-columns:1fr 1fr;margin-top:12px}.findings button:hover{border-color:#64b4ad}.findings b,.notice h4{color:var(--amber)}.findings h3{margin:5px 0 10px;font-size:17px}.findings p{font-size:14px}.wide{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}th,td{border-bottom:1px solid var(--line);padding:10px 12px;text-align:left}th{color:var(--sub);font-size:13px;background:#13212c}td.fixed,.verdict b{color:var(--teal)}.notice,.verdict{margin-top:16px;padding:14px 18px;border-left:3px solid var(--amber);background:#211f1d}.verdict{border-color:var(--teal);background:#12292b}.verdict b{white-space:nowrap}.notice h4,.notice p,.turn h4,article h4{margin:0}.tabs{display:flex;gap:6px;margin:25px 0 18px;padding-bottom:8px;border-bottom:1px solid var(--line);overflow:auto}.tabs button,.end button{padding:7px 13px;white-space:nowrap;border-radius:6px}.end{margin-top:30px;display:flex;justify-content:space-between}.end button{border:1px solid var(--line)}article,.turn,details{margin:12px 0}article p{margin-bottom:0}.chip{display:inline-block;border-radius:5px;background:#182e39;color:#bde4eb;padding:3px 11px;margin:2px}details{border:1px solid var(--line);border-radius:7px;background:#0e1821}summary{padding:10px 14px;cursor:pointer;color:#b2d9e5;overflow-wrap:anywhere}pre{margin:0;background:#0b141d;padding:18px;white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.85 Consolas,"Microsoft YaHei",monospace;color:#d4e3ed;tab-size:2}.turn h4 small{float:right}footer{margin-top:32px;color:var(--sub);font-size:13px}.tips{border-top:1px solid var(--line);padding-top:14px} [hidden]{display:none!important}
@media(max-width:950px){.stats{grid-template-columns:1fr 1fr}.findings{grid-template-columns:1fr}}@media(max-width:750px){main{display:block}aside{position:relative;padding:12px;height:auto;border-bottom:1px solid var(--line)}.brand{padding:0;margin:0;border:0;font-size:16px}.brand span{display:none}aside small{display:none}nav{display:flex;overflow:auto;gap:6px}nav button{width:auto}section{padding:22px 16px}.turn h4 small{float:none}.stat{padding:12px}.stat strong{font-size:22px}pre{padding:12px;font-size:13px}}
</style></head>
<body><main><aside><div class="brand"><span>COC　/　LAB 01</span>场景加载测试</div><nav>__NAV__</nav><small><i></i>　有额外观察<br>←　→　切换案例<br>0　返回概览</small></aside>
<section id="home"><div class="eyebrow">CHG458　 /　 0.15.0　 /　 2026.12.16</div><h1>从剧情到战斗，谁补了哪些事实？</h1>
<p>12 场都进入了第一轮，模板、阵营与角色数值符合本批预期。最需要复核的是加载时写入的新线索，以及确认卡提前给出的答案。</p>
<div class="stats">__STATS__</div>
<h3>建议先看这四处</h3>
<div class="findings">
<button data-jump="L10"><b>L10　/　确认卡　↗</b><h3>会计 63 绑定正确，答案却提前出现</h3><p>玩家只说想查是否虚报。导演把“确实被动过手脚”写进成功描述，程序在掷骰前展示了这句话。</p><small>查看案例 → 确认卡预告的成功内容</small></button>
<button data-jump="L09"><b>L09　/　线索　↗</b><h3>票册上凭空多了一格空白</h3><p>补读的三项材料包括履历、车票样式和列车时刻。加载时补出的票册空格，随后成了 NPC 展示的证据。</p><small>对照工具调用、人物与场景、玩家正文</small></button>
<button data-jump="L05"><b>L05　/　判断权限　↗</b><h3>12 份提案都替调查员填了目标</h3><p>部分目标复述既有委托，部分添加了玩家未说的倾向。旧书店里，加载 Agent 写了“不想对旧友动手”。</p><small>人物与场景 → 进入导演首包的人物目标</small></button>
<button data-jump="L11"><b>L11　/　重复补读　↗</b><h3>身份没有泄露，私记读了两遍</h3><p>同一份原文已在加载输入中，模型又发起一次读取。玩家追问身份后，公开返回仍保留了面具人的秘密。</p><small>对照加载输入与首次工具调用</small></button>
</div>
<h3>本批的用量</h3>
<div class="wide"><table><thead><tr><th>请求阶段</th><th>次数</th><th>输入 Token</th><th>输出 Token</th></tr></thead><tbody><tr><td>场景加载</td><td>14</td><td>23,674</td><td>11,895</td></tr><tr><td>战斗导演</td><td>14</td><td>210,504</td><td>9,690</td></tr><tr><td>合计</td><td>28</td><td>234,178</td><td>21,585</td></tr></tbody></table></div>
<p>战斗导演占输入量约 90%。数字取自本批接口用量，包含重复前缀，未扣除缓存命中。查看各案的“工具调用”可核对逐次用量及挂载工具。</p>
<h3>怎样读这份报告</h3>
<p>每场使用独立 SQLite、真实模型和 Node 流程。合成剧情由本机接口送入。林岚敏捷固定为 85，便于观察玩家先动时的交接。加载结束后，再提交一条测试输入，取得导演实际首包。L10 停在确认卡，其余停在下一次玩家决策。没有实掷或推进整场战斗。</p>
<p>“专项满足”只指该案例列出的程序或交接目标。额外观察来自对照剧情、模型提案和玩家可见信息，供讨论。补写氛围与角色反应通常合理，影响调查结论或替玩家决定目标的新增信息单独列出。</p>
<p class="tips">点击左侧案例，查看实际首包、模型提交参数、人物卡和玩家可见正文。两份首包正文均与请求记录逐条比对。报告只含合成资料，包含主持私有信息，请勿当作玩家视图。</p>
<footer>CHG458　·　离线报告　·　独立测试库与离线目录夹具　·　不接入正式房间</footer></section>
__SECTIONS__</main>
<script>
const ids=Array.from(document.querySelectorAll('section'),s=>s.id);
function switchTab(s,n){
 s.querySelectorAll('.panel').forEach((p,i)=>p.hidden=i!==n);
 s.querySelectorAll('[data-tab]').forEach((b,i)=>{b.classList.toggle('active',i===n);b.setAttribute('aria-pressed',i===n)});
}
function route(){
 const key=location.hash.slice(1);
 const id=ids.includes(key)?key:'home';
 document.querySelectorAll('section').forEach(s=>s.hidden=s.id!==id);
 document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('active',b.dataset.jump===id));
 switchTab(document.getElementById(id),0);
 document.querySelector('nav button.active')?.scrollIntoView({block:'nearest',inline:'nearest'});
 window.scrollTo(0,0);
}
function jump(id){if(location.hash.slice(1)===id)route();else location.hash=id}
document.addEventListener('click',e=>{
 const b=e.target.closest('button');
 if(!b)return;
 if(b.dataset.jump)jump(b.dataset.jump);
 if(b.dataset.tab)switchTab(b.closest('section'),Number(b.dataset.tab));
});
document.addEventListener('keydown',e=>{
 if(e.metaKey||e.ctrlKey||e.altKey)return;
 if(e.key==='0')jump('home');
 if(['ArrowRight','ArrowLeft'].includes(e.key)){
 e.preventDefault();const i=ids.indexOf(document.querySelector('section:not([hidden])').id);
 jump(ids[(i+(e.key==='ArrowRight'?1:-1)+ids.length)%ids.length]);
 }
});
window.addEventListener('hashchange',route);route();
</script></body></html>"""
stats=card("加载并接到导演首包","12 / 12")+card("模型请求","28")+card("处理中断","0")+card("玩家待确认","1")
out=base/'results/CHG458_战斗场景加载十二案.html'
out.write_text(template.replace('__NAV__',nav).replace('__STATS__',stats).replace('__SECTIONS__',sections),'utf8')
print(out,out.stat().st_size)
