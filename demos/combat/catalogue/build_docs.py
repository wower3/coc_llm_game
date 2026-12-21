"""Build a local review document from the validated reference snapshot, not a game UI."""
from collections import Counter
import json
from pathlib import Path
import re

from .repository import DATA, SCHEMA, load_document

BASE = Path(__file__).resolve().parents[1]
STATUS = {'official_matched':'官方公开表匹配','handbook_transcribed':'手册网页转录补充',
          'adjudicated':'已批准裁定（含推断）','source_conflict':'来源存在分歧','unarmed_reference':'徒手参考','partial':'部分待核'}
CATEGORIES = {'unarmed':'徒手','bow':'弓与弩','thrown':'投掷','handgun':'手枪','rifle':'步枪',
              'shotgun':'霰弹枪','assault_rifle':'突击步枪','submachine_gun':'冲锋枪','machine_gun':'机枪',
              'explosive':'爆炸物','artillery':'火炮','flamethrower':'喷火器',
              'special_projectile':'特殊发射武器','special_effect':'特殊效果','melee':'近战'}


def main():
    doc = load_document()
    runtime_release=json.loads((BASE/'package.json').read_text(encoding='utf-8'))['version']
    records = doc['profiles']
    sources = json.loads((DATA.parent/'source_registry.json').read_text(encoding='utf-8'))
    fields = []
    for line in SCHEMA.read_text(encoding='utf-8').splitlines():
        m = re.match(r"    (\w+) (.+?) COMMENT '([^']*)',?$", line)
        if m:
            key, sql, description = m.groups()
            fields.append({'key':key, 'sql':sql, 'description':description,
                           'populated':sum(p[key] not in (None,[],{}) for p in records)})
    assert {f['key'] for f in fields} == set(records[0])
    unresolved=sum(bool(p['unresolved_fields']) for p in records)
    resolved=sum(any(i.get('resolution')=='official_authoritative' for i in p['issues']) for p in records)
    adjudicated=[p for p in records if p['verification_status']=='adjudicated']
    official_matches=len(json.loads((DATA.parent/'official_matches.json').read_text(encoding='utf-8'))['matches'])
    mechanism_count=sum(p['weapon_mechanism'] is not None for p in records)
    base_skill_count=sum(p['base_skill_percent'] is not None for p in records)
    payload = {'revision':doc['definition_revision'], 'sha256':doc['profiles_sha256'],
               'profiles':records, 'fields':fields, 'sources':sources,
               'status':STATUS, 'categories':CATEGORIES}
    embedded = json.dumps(payload,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
    output = BASE/'docs'/'武器战斗属性表.html'
    output.write_text(TEMPLATE.replace('/*PAYLOAD*/',embedded).replace('/*RUNTIME_RELEASE*/',runtime_release).replace('/*UNRESOLVED_COUNT*/',str(unresolved)).replace('/*RESOLVED_COUNT*/',str(resolved)).replace('/*ADJUDICATED_COUNT*/',str(len(adjudicated))).replace('/*MECHANISM_COUNT*/',str(mechanism_count)).replace('/*BASE_SKILL_COUNT*/',str(base_skill_count)),encoding='utf-8')
    counts = Counter(p['verification_status'] for p in records)
    lines = ['# 武器战斗属性表与查询', '',
        '[打开完整可搜索HTML表](./武器战斗属性表.html)。CHG322，资料修订 `'+doc['definition_revision']+'`。', '',
        'MySQL `combat_weapon_profiles` 已实际建立并导入105条（104种现有武器＋徒手），48项定义属性＋`updated_at`，共49列。原 `weapons` 完整行保留在 `legacy_source`，原表没有修改。', '',
        '这是当前资料与查询层。战斗Demo/*RUNTIME_RELEASE*/启动时从MySQL只读加载并校验105条定义，按不可变快照给导演及执行器共用；已接线14种普通近战＋徒手，其他90条不能执行。仍只有两个工具，没有新增查询工具。', '',
        '## 来源与核验边界', '',
        f'{official_matches}条武器按官方公开表明确名称匹配，其中两条旧中文名对应关系已获用户裁定；另以七版调查员手册106—107、250—255页网页转录补充。转录未作原PDF逐页视觉核验。条目标签为：'+ '、'.join(STATUS[k]+str(v)+'条' for k,v in counts.items())+'。', '',
        f'按用户CHG320决定，官方公开值优先于手册网页转录；{resolved}条已裁定，不再因转录不同列为待核。双方原值仍留在issues，标记official_authoritative。', '',
        f'用户已批准CHG321稿中的{len(adjudicated)}条裁定并由CHG322应用；现有核心待核清单剩{unresolved}条。裁定包含上下文推断/规则解释，来源不改称官方原文。`ammo_kind`仍未补核，`weapon_mechanism`仅{mechanism_count}条已有值，装填没有完整执行；基础几率{base_skill_count}条有资料，绝不替代人物当前技能。', '',
        '本轮按用户要求扩大网站搜索，找到Roll20授权资料、修订版手册网页转录、官方模组参考PDF与作者勘误发布入口。Roll20与Wiki可能共用基础文本，不能视作两次独立校对；2022勘误附件本轮未能取得全文，不记为已读。Pulp及旧版数值不混作普通七版标准。', '',
        '## 取值方式', '',
        '武器表决定所用专长、伤害式、DB用法、穿刺、射程和模式限制；人物当前可信状态提供技能、STR/SIZ、所持实例和余弹。检定前按所选模式读取当前技能，保存定义指纹与人物版本；查询本身不授权持有、行动或掷骰。', '',
        '实际MySQL已验证：斧技能20→35，返回20→35；手枪读取人物45；同一突击步枪单发读取步枪/霰弹枪70，自动读取冲锋枪25。缺少所需技能时拒绝，不回退斗殴80或资料基础几率。', '',
        '```powershell',
        r'.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli verify',
        r'.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli search 手枪',
        r'.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli get weapon_030',
        r'.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli check-inputs weapon_066 --actor <当前可信人物.json> --mode full_auto',
        '```', '',
        '程序入口：`WeaponCatalogue.search/get/check_inputs`。详情见 [catalogue说明](../catalogue/README.md)。', '',
        '## 完整字段', '', '| 字段 | SQL类型及约束 | 用途 | 有非空内容的条目数 |', '|---|---|---|---|']
    for f in fields:
        lines.append('| `'+f['key']+'` | '+f['sql']+' | '+f['description']+' | '+str(f['populated'])+'/105 |')
    lines += ['| `updated_at` | TIMESTAMP(6) | 此资料行写入时间，不是游戏时钟 | 数据库维护 |', '',
        '空数组/空对象可能表示不适用或未补核，须连同 `field_sources`、`unresolved_fields` 和具体模式使用，不能统一解释为零。`impaling=NULL` 不等于false。数值为字符串的DECIMAL已规范化，避免浮点和内容指纹变化。', '',
        '## 已按官方裁定', '', '| 武器 | 属性 | 当前采用值 |', '|---|---|---|',
        '| 石块、掷矛 | 射程 | STR÷5码 |', '| 骑兵长矛 | 穿刺 | 可以穿刺 |',
        '| 李恩菲尔德 | 容量 | 10发 |', '| 12号半自动霰弹枪 | 每轮使用 | 1(2) |', '| 刘易斯 | 容量 | 47/97发 |', '',
        '## 已批准并应用的补全裁定', '', '| 武器 | 采用内容与适用边界 |', '|---|---|']
    for p in adjudicated:
        issue=next(i for i in p['issues'] if i['field']=='adjudication')
        lines.append('| '+p['name']+' | '+issue['summary']+' '+issue['boundary']+' |')
    lines += ['', '五种爆炸物impaling=true连同conditional_impaling条件一起保存，check_inputs返回rule_constraints及模式限制。当前仅资料/查询，执行器尚未实现爆炸；不能仅看true就给每次触发增加极难伤害。', '',
        '## 当前已识别待核条目', '', '| ID | 名称 | 待核字段 |', '|---|---|---|']
    lines += ['| '+p['weapon_id']+' | '+p['name']+' | '+', '.join(p['unresolved_fields'])+' |' for p in records if p['unresolved_fields']]
    lines += ['', '重剑 `weapon_022`：当前/*RUNTIME_RELEASE*/已采用新资料的impaling=false，替代上一版冻结绑定true；已覆盖程序极难伤害及真实模型案例。普通七版转录与Pulp标记不混用，此项来源边界继续保留。', '',
        '## 来源入口', '']
    for s in sources['sources']:
        title=s.get('book',s['id'])
        urls=s.get('urls',[]) + ([s['url']] if s.get('url') else [])
        lines.append('- '+title+'：'+s['scope']+ ('；'+'、'.join('[原始页面]('+u+')' for u in urls) if urls else ''))
    lines += ['', '资料总指纹：`'+doc['profiles_sha256']+'`。HTML为此导出的离线阅读快照，不调用模型、不访问房间或写数据库；数据库是安装后查询权威，修改需有依据、重新生成快照并显式核验。', '']
    (BASE/'docs'/'武器战斗属性表.md').write_text('\n'.join(lines).replace('/*RUNTIME_RELEASE*/',runtime_release),encoding='utf-8')
    print(json.dumps({'rows':len(records),'fields':len(fields),'html':str(output),'bytes':output.stat().st_size},ensure_ascii=False))


TEMPLATE = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CoC七版 · 武器战斗属性表</title><style>
:root{color-scheme:light;--ink:#203a33;--muted:#64736b;--line:#d6ddd5;--paper:#f7f5ed;--gold:#986d2e;--warn:#8d432d}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.7 system-ui,"Microsoft YaHei",sans-serif}header{background:#18352e;color:#fff;padding:38px max(24px,calc((100vw - 1360px)/2))}header small{letter-spacing:.13em;color:#dac69a}h1{font-size:clamp(27px,4vw,42px);margin:6px 0 12px}header p{color:#d2ded6;max-width:900px;margin:0}main{max-width:1408px;margin:auto;padding:28px 24px 70px}a{color:#745021}button,input,select{font:inherit}button{cursor:pointer}button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid #b98d46;outline-offset:3px}.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:22px}.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:18px}.card b{display:block;font-size:30px;line-height:1.3}.card span{color:var(--muted);font-size:14px}.notice{border-left:4px solid #b4853e;background:#ecebdc;padding:15px 20px;margin:18px 0}.notice strong{display:block}.tabs{display:flex;gap:8px;flex-wrap:wrap;margin:28px 0 18px}.tabs button{padding:10px 18px;border:1px solid var(--line);border-radius:7px;background:white;color:var(--ink)}.tabs button[aria-selected=true]{background:var(--ink);color:white}.toolbar{display:grid;grid-template-columns:2fr 1fr 1fr;gap:12px;margin:18px 0}.toolbar input,.toolbar select{min-width:0;width:100%;border:1px solid #bfc9be;border-radius:6px;background:white;color:var(--ink);padding:10px 12px}.toolbar label{font-size:14px;color:var(--muted)}#result-count{margin:0 0 12px;color:var(--muted)}.table-wrap{overflow:auto;border:1px solid var(--line);border-radius:10px;background:#fff}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;border-bottom:1px solid #e3e7df;padding:13px 14px;vertical-align:top}th{background:#e8ece4;color:#304d40;white-space:nowrap}tbody tr:last-child td{border-bottom:0}tbody tr:hover{background:#faf9ef}.weapon-name{border:0;background:none;color:#294e3f;padding:0;font-weight:650;text-align:left;text-decoration:underline;text-underline-offset:4px}.sub{display:block;color:var(--muted);font-size:12px;overflow-wrap:anywhere}.tag{display:inline-block;border-radius:5px;background:#e4eee3;color:#37543c;padding:2px 7px;font-size:12px;white-space:nowrap}.tag.warn{background:#f9e6d7;color:var(--warn)}.fields{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:13px}.field{padding:16px;background:white;border:1px solid var(--line);border-radius:8px;overflow-wrap:anywhere}.field code{font-weight:650}.field p{margin:8px 0;font-size:14px}.field small{color:var(--muted)}h2{font-size:25px}h3{font-size:19px;margin-top:25px}.source-list article{background:white;border:1px solid var(--line);border-radius:8px;padding:18px;margin:12px 0;overflow-wrap:anywhere}.source-list p{margin:7px 0}.source-list a{display:block}.examples{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}.examples div{border:1px solid var(--line);border-radius:8px;background:white;padding:17px}.examples b{display:block;color:#395741;font-size:23px}dialog{width:min(1000px,calc(100vw - 32px));max-height:88vh;padding:0;border:1px solid #aebaab;border-radius:12px;background:#f7f6ef;color:var(--ink)}dialog::backdrop{background:#112a24a6}.dialog-head{position:sticky;top:0;background:#18352e;color:white;padding:18px 22px;display:flex;align-items:center;gap:18px;z-index:1}.dialog-head h2{font-size:23px;margin:0;flex:1}.dialog-head button{background:#ffffff14;border:1px solid #a9b9a5;color:white;border-radius:6px;padding:7px 14px}.dialog-body{padding:22px}.dialog-body code,pre{white-space:pre-wrap;overflow-wrap:anywhere}pre{background:#e9ede4;padding:14px;border-radius:7px;font-size:12px;line-height:1.6}details{border:1px solid var(--line);border-radius:7px;padding:12px 15px;margin:10px 0;background:white}summary{cursor:pointer;font-weight:600}footer{color:var(--muted);font-size:13px;margin-top:32px;overflow-wrap:anywhere}[hidden]{display:none!important}
.dialog-body{min-width:0;overflow-x:clip;overflow-wrap:anywhere}.dialog-body details{min-width:0}.dialog-body pre{min-width:0;max-width:100%;overflow:auto}.dialog-body summary{overflow-wrap:anywhere}
@media(max-width:900px){.fields{grid-template-columns:repeat(2,minmax(0,1fr))}.examples{grid-template-columns:1fr}.toolbar{grid-template-columns:1fr 1fr}.toolbar label:first-child{grid-column:1/-1}}@media(max-width:540px){header{padding:28px 18px}main{padding:20px 16px 50px}.cards{grid-template-columns:1fr 1fr;gap:10px}.card{padding:13px}.card b{font-size:25px}.fields{grid-template-columns:1fr}.toolbar{grid-template-columns:1fr}.toolbar label:first-child{grid-column:auto}th,td{padding:10px}.dialog-body{padding:14px}.dialog-head{padding:14px}.dialog-head h2{font-size:19px}}
@media print{header{background:white;color:black}header p,header small{color:#333}.tabs,.toolbar,dialog{display:none!important}section[hidden]{display:block!important}.table-wrap{overflow:visible}table{font-size:10px}th,td{padding:5px}.fields{grid-template-columns:repeat(2,1fr)}.field{break-inside:avoid}main{padding:0}.cards{margin-top:18px}}
</style></head><body>
<header><small>THE CASEBOOK / COMBAT REFERENCE</small><h1>CoC七版 · 武器战斗属性表</h1><p>从现有104种武器补充而来。查看所用技能、伤害、射程、使用频率、供弹与来源；每个名称均可展开完整字段。</p></header>
<main><div class="cards"><div class="card"><b>105</b><span>104种武器＋徒手</span></div><div class="card"><b>48＋1</b><span>定义字段＋数据库更新时间</span></div><div class="card"><b>/*UNRESOLVED_COUNT*/</b><span>条现有清单尚未裁定</span></div><div class="card"><b>/*RUNTIME_RELEASE*/</b><span>MySQL启动快照；15项规则已接线</span></div></div>
<div class="notice"><strong>资料表及当前普通近战执行已接通。</strong>当前/*RUNTIME_RELEASE*/导演与执行器共用MySQL启动只读快照；14种普通近战＋徒手已接线。资料覆盖全目录，不代表射击、爆炸或特殊效果已能执行。人物实时技能、所持实例和剩余弹药另取当前状态。</div>
<nav class="tabs" role="tablist" aria-label="资料视图"><button role="tab" id="tab-catalogue" aria-controls="catalogue" aria-selected="true" data-tab="catalogue">完整武器表</button><button role="tab" id="tab-fields" aria-controls="fields" aria-selected="false" data-tab="fields">字段与取值</button><button role="tab" id="tab-sources" aria-controls="sources" aria-selected="false" data-tab="sources">来源与待核</button></nav>
<section id="catalogue" role="tabpanel" aria-labelledby="tab-catalogue"><div class="toolbar"><label>名称、英文别名或技能<input id="search" placeholder="例如 手枪 / Thompson / 格斗（斧）" type="search"></label><label>类别<select id="category"><option value="">全部类别</option></select></label><label>核验范围<select id="status"><option value="">全部条目</option><option value="unresolved">有核心待核字段</option><option value="official_resolved">已按官方裁定</option></select></label></div><p id="result-count" aria-live="polite"></p><div class="table-wrap"><table><thead><tr><th>武器与ID</th><th>检定技能</th><th>伤害 / DB</th><th>射程</th><th>每轮使用</th><th>容量 / 故障</th><th>来源状态</th></tr></thead><tbody id="rows"></tbody></table></div><p class="sub">窄屏可在表格内横向查看。NULL表示未核或不适用，须打开详情查看来源；不能直接当作0或false。</p></section>
<section id="fields" role="tabpanel" aria-labelledby="tab-fields" hidden><h2>武器定义与人物当前状态分别取值</h2><p>表中登记“使用哪个专长”；真正的检定值来自人物当前可信的 skills。缺少专长时查询明确拒绝，不自动套斗殴或基础几率。规则计算还须核对装备、模式、余弹和当前机会。</p><div class="examples"><div>斧 / 当前人物技能改变<b>20 → 35</b>两次查询分别读取当前值；不是武器固定命中率。</div><div>手枪 / 人物技能<b>45</b>取handgun，不取斗殴80。</div><div>突击步枪 / 选择模式<b>单发70 / 自动25</b>分别读取步枪/霰弹枪与冲锋枪专长。</div></div><h3>完整字段字典</h3><p>48项定义属性，下方“有内容”只统计非空值，不等于逐字段全部经官方核实。ammo_kind仍未补核；weapon_mechanism已有/*MECHANISM_COUNT*/条，其余尚未补核；基础几率有/*BASE_SKILL_COUNT*/条资料值。第49列updated_at由数据库维护。</p><div id="field-grid" class="fields"></div></section>
<section id="sources" role="tabpanel" aria-labelledby="tab-sources" hidden><h2>来源、版本分歧与待核边界</h2><p>优先使用官方公开资料，手册网页转录补齐其未覆盖武器。官方公开值与手册转录不同时，按用户决定采用官方值；保留双方原值供对照，已裁定字段不再待核。不靠相似名称或原表顺序合并。</p><div class="notice"><strong>/*UNRESOLVED_COUNT*/条核心待核；另有/*RESOLVED_COUNT*/条已按官方裁定。</strong>原10条已按用户批准稿应用：更正两项名称、回旋镖公式/射程、两项射程单位及五种爆炸物的条件性穿刺。名称匹配与补全依据均保留，不能把推断改称官方逐字确认；其他预留属性仍未全核。</div><p>扩大搜索还找到了Roll20授权资料、修订版手册转录、官方模组PDF及作者勘误入口。Roll20与Wiki可能共用底稿；未能取得的2022勘误附件不记为已读。Pulp、旧版和普通七版不混用。公开托管的书页转录未做原PDF逐页视觉核验。</p><details><summary>上一版绑定与本版接入有一处行为变化</summary><p>重剑weapon_022：本版/*RUNTIME_RELEASE*/采用资料表impaling=false，上一版0.3.0冻结绑定为true。程序与真实模型均已单独回归；继续保留普通七版与Pulp的来源区别。</p></details><h3>已按官方裁定</h3><p>以下/*RESOLVED_COUNT*/条保留转录差异，但按官方值使用，不再因该差异列为待核。</p><div class="table-wrap"><table><thead><tr><th>武器</th><th>字段</th><th>采用的官方值</th><th>转录对照</th></tr></thead><tbody id="resolved-rows"></tbody></table></div><h3>已批准的补全裁定 · /*ADJUDICATED_COUNT*/条</h3><p>下列采用用户批准值，保留理由与适用范围；它们与“官方原文”分开标识。</p><div class="table-wrap"><table><thead><tr><th>武器</th><th>采用内容</th><th>适用边界</th></tr></thead><tbody id="adjudicated-rows"></tbody></table></div><h3>现有清单中尚未裁定项</h3><div class="table-wrap"><table><thead><tr><th>武器</th><th>字段</th></tr></thead><tbody id="unresolved-rows"></tbody></table></div><h3>实际查阅和研究入口</h3><div class="source-list" id="source-list"></div></section>
<footer><p>CHG322 · <span id="revision"></span> · 离线阅读快照，不访问模型、数据库或房间。</p><p>资料指纹：<span id="fingerprint"></span></p><a href="武器战斗属性表.md">说明与查询用法</a> · <a href="战斗Demo架构图.html#weapons">当前执行架构</a></footer></main>
<dialog id="detail" aria-labelledby="detail-title"><div class="dialog-head"><h2 id="detail-title"></h2><button id="close-detail" type="button">关闭</button></div><div class="dialog-body" id="detail-content"></div></dialog>
<script type="application/json" id="catalogue-data">/*PAYLOAD*/</script>
<script>
'use strict';
const data=JSON.parse(document.getElementById('catalogue-data').textContent);
const byId=new Map(data.profiles.map(p=>[p.weapon_id,p]));
const $=id=>document.getElementById(id);
function el(tag,text,className){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(className)n.className=className;return n;}
function pretty(v){return v===null?'未核 / 不适用（查看来源）':typeof v==='object'?JSON.stringify(v,null,2):String(v);}
function range(p){return p.range_kind==='touch'?'接触':p.range_kind==='placed'?'布置':p.range_kind==='not_applicable'?'不适用':(p.range_formula||p.range_value||p.damage_bands.map(b=>b.up_to).join('/'))+' '+({yard:'码',foot:'英尺'}[p.range_unit]||'单位待核');}
function damage(p){return (p.damage_formula||p.damage_bands.map(b=>b.damage_formula).join('/')||p.special_effects.map(s=>s.effect).join('/')||'待核')+' / DB '+p.db_mode;}
function button(p){const b=el('button',p.name,'weapon-name');b.type='button';b.dataset.weapon=p.weapon_id;b.addEventListener('click',()=>openDetail(p.weapon_id));return b;}
function showTab(id){document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.tab===id)));for(const s of ['catalogue','fields','sources'])$(s).hidden=s!==id;}
function openDetail(id){const p=byId.get(id);if(!p)return;$('detail-title').textContent=p.name+' · '+p.weapon_id;const body=$('detail-content');body.replaceChildren();body.append(el('p',data.status[p.verification_status]+'；定义修订 '+p.definition_revision));
if(p.unresolved_fields.length)body.append(el('div','核心待核：'+p.unresolved_fields.join('、'),'notice'));
if(p.issues.length){const d=el('details');d.open=true;d.append(el('summary','来源差异与说明'),el('pre',pretty(p.issues)));body.append(d);}
for(const f of data.fields){const d=el('details');d.append(el('summary',f.key+' · '+f.description),el('pre',pretty(p[f.key])));body.append(d);}
$('detail').showModal();}
function render(){const q=$('search').value.trim().toLocaleLowerCase();const cat=$('category').value;const status=$('status').value;const rows=data.profiles.filter(p=>(!cat||p.category===cat)&&(!status||(status==='unresolved'?p.unresolved_fields.length:status==='official_resolved'?p.issues.some(i=>i.resolution==='official_authoritative'):p.verification_status===status))&&(!q||[p.name,p.weapon_id,p.skill_key,p.skill_label,...p.aliases].join(' ').toLocaleLowerCase().includes(q)));const body=$('rows');body.replaceChildren();for(const p of rows){const tr=el('tr');const first=el('td');first.append(button(p),el('span',p.weapon_id,'sub'));tr.append(first,el('td',p.skill_label),el('td',damage(p)),el('td',range(p)),el('td',p.uses_per_round_text||'待核'),el('td',(p.ammo_capacity_text||'—')+' / '+(p.malfunction_threshold??'—')));const last=el('td');last.append(el('span',data.status[p.verification_status],'tag'+(p.unresolved_fields.length?' warn':'')));if(p.unresolved_fields.length)last.append(el('span',p.unresolved_fields.length+'项核心待核','sub'));tr.append(last);body.append(tr);}$('result-count').textContent='显示 '+rows.length+' / '+data.profiles.length+' 条';}
for(const [key,label] of Object.entries(data.categories)){const o=el('option',label);o.value=key;$('category').append(o);}
for(const [key,label] of Object.entries(data.status)){if(!data.profiles.some(p=>p.verification_status===key))continue;const o=el('option',label);o.value=key;$('status').append(o);}
for(const f of data.fields){const card=el('article',undefined,'field');card.append(el('code',f.key),el('p',f.description),el('small',f.sql+' · '+f.populated+'/105条有内容'));$('field-grid').append(card);}
for(const p of data.profiles.filter(p=>p.unresolved_fields.length)){const tr=el('tr');const td=el('td');td.append(button(p),el('span',p.weapon_id,'sub'));tr.append(td,el('td',p.unresolved_fields.join('、')));$('unresolved-rows').append(tr);}
for(const p of data.profiles){for(const i of p.issues.filter(i=>i.resolution==='official_authoritative')){const tr=el('tr');const td=el('td');td.append(button(p),el('span',p.weapon_id,'sub'));tr.append(td,el('td',i.field),el('td',pretty(i.existing)),el('td',pretty(i.handbook)));$('resolved-rows').append(tr);}}
for(const p of data.profiles.filter(p=>p.verification_status==='adjudicated')){const i=p.issues.find(i=>i.field==='adjudication');const tr=el('tr');const td=el('td');td.append(button(p),el('span',p.weapon_id,'sub'));tr.append(td,el('td',i.summary),el('td',i.boundary));$('adjudicated-rows').append(tr);}
for(const s of data.sources.sources){const box=el('article');box.append(el('strong',s.book||s.id),el('p',s.scope));for(const url of [...(s.urls||[]),...(s.url?[s.url]:[])]){const a=el('a',url);a.href=url;a.target='_blank';a.rel='noreferrer';box.append(a);}if(s.path)box.append(el('p','项目记录：'+s.path));$('source-list').append(box);}
$('revision').textContent=data.revision;$('fingerprint').textContent=data.sha256;
document.querySelectorAll('[data-tab]').forEach(b=>b.addEventListener('click',()=>showTab(b.dataset.tab)));
['search','category','status'].forEach(id=>$(id).addEventListener(id==='search'?'input':'change',render));
$('close-detail').addEventListener('click',()=>$('detail').close());render();
window.combatCatalogue={data,render,showTab,openDetail};
</script></body></html>'''

if __name__=='__main__':
    main()
