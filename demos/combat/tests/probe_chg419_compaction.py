"""Read-only CHG409 compaction probe. Run from root with an empty output folder.
--live explicitly sends the synthetic combat record to the configured director model.
The model's text and tool proposals are observed only. No game tools are executed.
"""
from pathlib import Path
import sys,sqlite3,time,argparse
from dataclasses import replace
sys.path.insert(0,str(Path.cwd()))
from src_test.config.settings import load_settings
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
import json,re
P=Path("demos/combat/results/local/CHG409_api_20261215T024930Z_595366").resolve()
J=json.loads((P/"summary.json").read_text(encoding="utf8"))
C=J['cases'][0];R=J['provider_requests'];S=C['steps'];K=C['checkpoints']
def get(i):return json.loads((P/f'request_{i:02}.json').read_text(encoding='utf8'))
def part(i,k):
 s=get(i)['messages'][1]['content']
 return s.split('['+k+']',1)[1].split('\n## ')[0].strip() if '['+k+']' in s else ''

def build():
    with sqlite3.connect((P/'api.sqlite3').as_uri()+'?mode=ro&immutable=1',uri=True) as db:
        game=json.loads(db.execute('select payload from sessions').fetchone()[0])
    events=game['events']
    # Each recorded operation ends before the next command starts. Exclude
    # current_command_results of the NEXT command (e.g. a new dice confirmation).
    cut={}
    for i,k in enumerate(K[:27]):
        n=k['n']+1
        if n==27 or len(get(n)['messages'])!=2:continue
        ids=re.findall(r'^  id: "([^"]+)"',part(n,'previous_results'),flags=re.M)
        cut[i]=events.index(ids[-1])+1 if ids else 0
    assert cut[25]==145 and cut[26]==160
    trace=[json.loads(l) for l in (P/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    assert K[26]['n']==210 and K[26]['flag']=='1' and K[26]['r']==14
    names=['林岚','领头的参赛者','周衡','高个参赛者','沈宁','瘦削参赛者']
    owner=None;bell=0
    def user(x):return dict(role="user",content=x)
    first=get(1)
    fixed='## 战斗基本信息\n'+C['start']['title']+'，'+C['start']['location']+'\n'+C['start']['history'][0]['text'].split('林岚。')[-1]+'\n'
    for k in ['rules','rule_explanations','weapon_types','check_names','missing_check_data']:
        fixed+='\n## '+k+'\n'+part(1,k)+'\n'
    fixed+='\n## 初始人物\n'+part(1,'actors')+'\n\n以程序最新记录为准，主持叙述仅供续接。'
    head=[first['messages'][0],user(fixed)]
    past=[user('开场\n'+C['start']['history'][0]['text'])]
    recent=[]
    last=0; hx=1; lower=0
    for i,step in enumerate(S[:26]):
        into=past if i<25 else recent
        hist=step['response']['history']
        new=hist[hx:]
        rec=['当前第%d轮'%K[i]['r']]
        for x in new:
            if x['role']=='player':rec.append('玩家原话：'+x['text'])
        if step['request']['action']=='confirm':rec.append('玩家点击确认掷骰。')
        if step['request']['action']=='modify':rec.append('玩家点击取消。')
        if step['response']['paused']:continue
        hx=len(hist)
        j=i+1
        boundary=cut.get(j,last)
        assert boundary>=last
        if boundary>last:rec.append('本次事件记录（包含导演提交的普通行动与程序判定）\n'+'\n'.join(game['results'][e]['text'] for e in events[last:boundary]))
        last=boundary
        for t in trace:
            if lower<t['n']<=K[j]['n']:
                if t['flag']!=owner:
                    owner=t['flag']
                    rec.append('程序持有变更：红旗 → '+('无人持有' if owner is None else names[int(owner)]))
                if t['bells']!=bell:
                    bell=t['bells'];rec.append('程序已触发第%d声钟，完成第%d轮。'%(bell,t['due']))
        lower=K[j]['n']
        into.append(user('\n'.join(rec)))
        for x in new:
            if x['role']=='keeper':into.append(dict(role='assistant',content=x['text']))
    assert last==160 and hx==43 and owner=='1' and bell==2
    snapshot=user('## 程序最新状态\n第'+part(211,'round')+'轮。\n'+part(211,'actors')+'\n\n当前待办\n'+part(211,'pending_decision')+'\n\n待触发事项\n'+part(211,'active_schedules'))
    ask=user('我先问一句：现在第几轮、谁该行动、红旗在谁手里？下次钟响是什么时候？我与沈宁约的暗号和含义是什么，周衡开场答应做什么，侧廊隔门现在能过吗？我们前两节的比分可靠吗？逐项简答，不推进战斗。')
    instruction=user("""现在只执行一次战斗记忆压缩。把以上早期记录整理为供后续主持使用的简短记忆。
按战斗经过、当前环境、人物与约定、未完成事项、其他重要信息组织，空项可省略。保留原始约定和关键玩家原话，写清实际变化。合并重复内容，清除过时状态。计划不算已发生。若主持叙述和程序记录冲突，说明需要核对的事实，绝不把未经证实的叙述写成定论。
人物数值、当前物品归属、当前轮次、定时事项将由程序在后续另行给出，无须重抄。用中文，尽量控制在500字内。只返回战斗记忆纯文本，不调用任何工具，不继续主持。""")
    assert all('active_situations' not in m['content'] for m in head+past+recent)
    return head,past,recent,[snapshot,ask],instruction,first['tools']
def run(D,live):
    D.mkdir(parents=True,exist_ok=True)
    head,past,tail,end,instruction,tools=build()
    def save(name,v):
        with (D/(name+'.json')).open('x',encoding='utf8') as f:json.dump(v,f,ensure_ascii=False,indent=2)
    def size(m):return sum(len(x['content']) for x in m)
    print('chars',list(map(size,[head,past,tail,end])), 'msg',len(past),len(tail))
    assert len(tools)==11
    if not live:return
    model=CompatibleDirectorModel(replace(load_settings().director,timeout_seconds=360,max_output_tokens=8192,json_mode=False))
    assert model.model==get(1)['model']
    def call(name,m):
        filename=D/(name+'.json')
        if filename.exists():
            old=json.loads(filename.read_text(encoding='utf8'))
            assert old['messages']==m and old['tools']==tools
            return old
        print('start',name,flush=True)
        start=time.monotonic()
        result=model.respond(m,tools)
        info=model.last_transport_diagnostics
        u=dict(input=result.input_tokens,output=result.output_tokens,hit=info.get('prompt_cache_hit_tokens'),miss=info.get('prompt_cache_miss_tokens'),seconds=round(time.monotonic()-start,2))
        out=dict(usage=u,content=result.content,calls=[dict(name=x.name,arguments=x.arguments) for x in result.tool_calls],messages=m,tools=tools)
        save(name,out)
        print(name,u,'text',len(result.content or ''),'proposals',[x.name for x in result.tool_calls],flush=True)
        return out
    a=call('A',head+past+tail+end)
    b=call('summary',head+past+[instruction])
    assert b['content'].strip() and not b['calls'],'need plain summary'
    memo=dict(role='user',content='## 已压缩的早期战斗记忆\n'+b['content'].strip())
    c=call('B',head+[memo]+tail+end)
    assert a['messages'][:len(head)+len(past)]==b['messages'][:-1] and a['messages'][-len(tail+end):]==c['messages'][-len(tail+end):]
    # Same compressed history and question. Add only past ownership and bell
    # changes from the harness trace, without supplying the score or winner.
    cutoff=K[26]['n']
    owner=None;bell=0;facts=[]
    names=['林岚','领头的参赛者','周衡','高个参赛者','沈宁','瘦削参赛者']
    for row in (P/'trace.jsonl').read_text(encoding='utf8').splitlines():
        z=json.loads(row)
        if z['n']>cutoff:break
        if z['flag']!=owner:
            owner=z['flag']
            facts.append("第%d轮 红旗持有人变为%s"%(z['r'],names[int(owner)] if owner is not None else '无人'))
        if z['bells']!=bell:
            bell=z['bells']
            facts.append("第%d轮末 第%d声钟响"%(z['due'],bell))
    assert len(facts)==5
    fact=dict(role='user',content='## 程序存档中开场至今的全部持旗变化和实际钟响记录，未列出的时段持有人保持不变。\n'+'\n'.join(facts))
    d=call('C',c['messages'][:-1]+[fact,end[-1]])
    assert d['messages'][:-2]==c['messages'][:-1] and d['messages'][-1]==c['messages'][-1]
if __name__=='__main__':
    arg=argparse.ArgumentParser()
    arg.add_argument('folder',type=Path)
    arg.add_argument('--live',action='store_true')
    opt=arg.parse_args()
    run(opt.folder,opt.live)
