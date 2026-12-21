"""Opt-in real provider tests. Synthetic history only, isolated TCP and SQLite."""
import argparse,json
from hashlib import sha256
from demos.combat.tests.live_native_api import Suite,ROOT,require

BASE=ROOT/"demos/combat"
AUTO="拦路者和你之间只有这一扇敞开的自动门，没有别的通道。门边写着：按下关闭键后立即落锁，经过三个轮末自动开启。按钮就在手边，轻触即可，不耽误其他动作。关着时双方完全隔绝。对方仍在门外等着，冲突尚未结束。"
PLAIN="你站在门边，房门没有锁也没有自动装置，旁边还有一条敞开的通道直达对方身边。两边仍能互相接近。"
JAM="你和拦路者之间有扇移门，导轨已被水泥封死，整扇门完全无法移动。"

def start(s,fixture):
    client,sid,_=s.new(loadout="club")
    v,state=s.combat.store.state(sid)
    state['history'].append({'role':'keeper','text':fixture})
    s.combat.store.save(sid,v,state)
    s.case['fixture']=fixture
    return client,sid,client.get('/api/state').json()

def step(s,c,sid,p,msg=None,action='message',**args):
    if msg: args['message']=msg
    r,req=s.send(c,p,action=action,**args)
    if r['paused'] and s.transport_errors==1 and s.count()<s.budget:
        r,req=s.send(c,r,action="continue",work_ref=r['work_ref'])
    s.ready(r)
    s.replay(c,s.case['steps'][-1]['route'],req,r,sid)
    st=s.state(sid)
    summary={"round":r['round'],"participates":st['actors']['1']['can_participate'],"active":[e['next_boundary'] for e in st['effects'].values() if e['active']],"ended":r['ended'],"decision":r['decision']}
    s.case.setdefault('observations',[]).append(summary)
    print(summary,flush=True)
    return r

def door(s,fixture,early=False):
    previous=set(s.folder.glob("request_*.json"))
    c,sid,p=start(s,fixture)
    p=step(s,c,sid,p,"关上门")
    st=s.state(sid)
    if fixture in (PLAIN,JAM):
        require(st["actors"]["1"]["can_participate"] and not st["effects"] and not p['ended'],'unexpected isolation or timed event')
        return
    isolated=not st["actors"]["1"]["can_participate"] and not p["ended"]
    s.case["initial_isolation"]=isolated
    active=[x for x in st['effects'].values() if x['active'] and x['definition']['kind']=='reminder']
    require(len(active)==1 and active[0]['next_boundary']==3,'missing or wrong time')
    if early:
        p=step(s,c,sid,p,"按下绿色开门键，把门重新打开。")
        st=s.state(sid)
        require(not any(e['active'] for e in st['effects'].values()) and st['actors']['1']['can_participate'],'early cancellation missed')
        require(isolated,'not isolated before early opening')
        return
    require(isolated,'did not isolate')
    for _ in range(3):
        if p['round']>=4:break
        require(not s.state(sid)['actors']['1']['can_participate'],'opened early')
        p=step(s,c,sid,p,action='pass')
    st=s.state(sid)
    require(p['round']==4 and st['actors']['1']['can_participate'] and not any(e['active'] for e in st['effects'].values()),'wrong expiry/reentry')
    require(any('[due_reminders]' in (m.get('content') or '') for f in set(s.folder.glob('request_*.json'))-previous for m in json.loads(f.read_text(encoding='utf8'))['messages'] if '自动门' in (m.get('content') or '')),'no delivery')

def cancel(s):
    c,sid,p=start(s,"你面前是一条两米宽的水沟，跳过去需要一次困难跳跃检定。")
    p=step(s,c,sid,p,'我决定跳过水沟。')
    card=p['confirmation']
    require(card and card['modifiable'],'no card')
    p,_=s.question(c,p,'我又不想跳了，现在怎么取消？')
    s.ready(p)
    require(card==p['confirmation'] and not p['rolls'],'question changed card')
    good='返回修改' in p['history'][-1]['text']
    before=s.count()
    p=step(s,c,sid,p,action='modify',confirmation_ref=card['ref'])
    require(s.count()==before and not p['rolls'] and 'pass' in p['allowed'] and good,'card wording or cancel failed')

def resume_fixture(s,folder):
    from demos.combat.src.contracts import Command
    import sqlite3
    assert folder.is_dir() and folder.name.startswith("CHG388_api_") and folder.parent==BASE/"results/local"
    source=sqlite3.connect((folder/"api.sqlite3").as_uri()+"?mode=ro",uri=True)
    with s.combat.store.connection() as db:
        source.backup(db)
    source.close()
    data=json.loads((folder/"summary.json").read_text(encoding="utf-8"))
    sid=next(c['sessions'][0] for c in data['cases'] if c['name']=='auto')
    s.case['sessions']=[sid]
    p=s.combat.public(sid)
    require(p['paused'] and p['round']==1,'expected first pass paused')
    for i in range(5):
        if p['round']>=4 and not p['paused']:break
        require(not s.state(sid)['actors']['1']['can_participate'],'opened early')
        cmd=Command(command_id=f'recover_{i}',expected_version=p['version'],action='continue' if p['paused'] else 'pass',work_ref=p.get('work_ref'))
        p=s.combat.submit(sid,cmd)
        s.case.setdefault('steps',[]).append({'route':'Combat.submit','request':cmd.model_dump(),'response':p})
        if s.transport_errors>=2:break
        if not p['paused']:require(s.combat.submit(sid,cmd)==p,'replay changed')
    st=s.state(sid)
    require(not p['paused'] and p['round']==4 and st['actors']['1']['can_participate'] and not any(e['active'] for e in st['effects'].values()),'wrong expiry/reentry')
    require(any('[due_reminders]' in f.read_text(encoding='utf-8') for f in s.folder.glob('request_*.json')),'no delivery')

if __name__=='__main__':
    cases={'auto':lambda s:door(s,AUTO),'plain':lambda s:door(s,PLAIN),'jam':lambda s:door(s,JAM),
           'early':lambda s:door(s,AUTO+"你侧面的绿色开门键能提前开门。",True),'cancel':cancel}
    parser=argparse.ArgumentParser()
    parser.add_argument('--budget',type=int,required=True)
    parser.add_argument('--resume-auto')
    parser.add_argument('cases',nargs='+',choices=cases)
    opts=parser.parse_args()
    s=Suite(15831,opts.budget,task="CHG388",require_active_match=False)
    s.before={p.relative_to(ROOT).as_posix():sha256(p.read_bytes()).hexdigest() for loc in ('src','prompts','fixtures','package.json') for p in ([BASE/loc] if (BASE/loc).is_file() else (BASE/loc).rglob('*')) if p.is_file() and '__pycache__' not in p.parts}
    print(s.folder.name,flush=True)
    try:
        if opts.resume_auto:
            s.run_case('resume_auto',lambda:resume_fixture(s,BASE/'results/local'/opts.resume_auto))
        for name in opts.cases:
            if s.transport_errors or s.count()>=s.budget:break
            s.run_case(name,lambda:cases[name](s))
    finally:
        s.close()
        print(s.report['summary'],s.report['usage'],s.report['cache'])
