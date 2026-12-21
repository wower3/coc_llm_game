"""Opt-in real-model game, run at repository root with the project venv.

live_chg409.py FRESH_OUTPUT_ROOT --budget 360
At WAIT i, write UTF-8 player text to <printed run folder>/choice_i.txt.
For offline scoring only, run live_chg409.py --score EXISTING_RUN_FOLDER.
The first run used 300 calls then resumed at a complete decision on a copy
after request 297. The rerun budget is explicit, separate from game limits.
"""
from pathlib import Path
import argparse, json, time, sys, socket, shutil
sys.path.insert(0,str(Path.cwd()))
from demos.combat.tests import live_native_api as api
from demos.combat.tests.live_chg402 import sources,comparable
from demos.combat.src import effects,situations
from demos.combat.src.contracts import SituationNote, Reminder
from demos.combat.src.runtime import load_settings
from demos.combat.tests.live_native_api import require
RULES="雨夜夺旗赛，林岚、周衡、沈宁对另外三人。全员点到为止，只争夺、阻拦、躲闪、接应，不伤人。仅一面红旗，交接要先放下再由下一位取起。第6、12、18轮末鸣钟，分值依次1、1、2。每节须本队至少两名不同成员实际先后持旗，且钟响时本队持旗才得分，无人持旗无人得分。前两次钟响后持旗者下次合法行动先把旗放回中央再争。第三声结束比赛，可平局。"
BELL="铜钟鸣响。按本节实际持旗记录报出该节得分和总分，记录赛况。前两声后持旗者下一次合法行动先归旗。第三声即第18轮末，宣布终场。"
START="周衡，帮我看住那个高个子！沈宁，我们约好，我喊『灯亮了』的时候你就来接应我。我先去拿旗！"
def init(s):
    s['title']='雨夜 · 三声钟响'
    s['location']='旧仓库内，中央木箱、货箱堆、麻袋、隔门和二楼走廊'
    s['opening']='雨水不断敲打铁皮屋顶。中央木箱上放着一面红旗。高个子盯着旗子，第一声哨响，轮到林岚。'+RULES
    s['history']=[dict(role='keeper',text=s['opening'])]
    for i,a in s['actors'].items():
        a['name']=a['name'].replace('拦路者','参赛者')
        a['weapon_ref']='unarmed_'+i
        del s['weapons']['weapon_'+i]
    s['objects']['flag']={'name':'红旗','holder':None,'revision':0,'description':'夺旗赛唯一的红旗'}
    situations.add(s,SituationNote(text=RULES,actor_refs=list(s['actors'])),'contest','opening')
    effects.manage(s,'add','bell',Reminder(kind='reminder',after_rounds=6,interval_rounds=6,duration={'kind':'occurrences','count':3},description=BELL),'比赛约定','opening')
    return s
def extract(s):
    g=s['flow']['G']
    return dict(r=g['round'],spent=g['spent'],current=s['flow']['ctx']['currentPlayer'],flag=s['objects']['flag']['holder'],
      items={i:[v['name'],v['holder']] for i,v in s['objects'].items()},bells=s['effects']['bell']['triggered'],
      due=(s['resolution'] or {}).get('completed_round'),live=[i for i,a in s['actors'].items() if a['can_participate']],
      hp=[a['hp'] for a in s['actors'].values()],rolls=len(s['rolls']),ended='gameover' in s['flow']['ctx'])
def score(folder):
    # Only inspect the version trace after commit. Never update the game or prompt.
    points = [0, 0]
    sides = {'0': 0, '2': 0, '4': 0, '1': 1, '3': 1, '5': 1}
    holders = set()
    last = 1
    owner = None
    bells = []
    with (folder / 'trace.jsonl').open(encoding='utf8') as trace:
        for line in trace:
            frame = json.loads(line)
            require(frame['r'] in (last, last + 1), 'missing round boundary')
            if frame['r'] != last:
                if last in (6, 12, 18):
                    side = sides.get(owner)
                    eligible = sum(sides[h] == side for h in holders) >= 2
                    if eligible:
                        points[side] += 2 if last == 18 else 1
                    bells.append(dict(round=last, holder=owner, held_by=sorted(holders),
                                      score=points.copy(), completed_round=frame['due'],
                                      triggers=frame['bells']))
                    holders.clear()
                last = frame['r']
            owner = frame['flag']
            if owner is not None:
                holders.add(owner)
    return bells


def main(s):
    initial=s.combat.engine.initial
    s.combat.engine.initial=lambda *a,**k:init(initial(*a,**k))
    c,sid,p=s.new(scenario='squad',loadout='club')
    s.combat.engine.initial=initial
    s.case.update(start=p,checkpoints=[],checks=[])
    orig=s.combat.store.save
    def save(sid,v,state,*a,**kw):
        result=orig(sid,v,state,*a,**kw)
        with (s.folder/'trace.jsonl').open('a',encoding='utf8') as f:
            print(json.dumps(dict(v=result,n=s.count(),**extract(state)),ensure_ascii=False),file=f)
        return result
    s.combat.store.save=save
    def mark():
        st=s.state(sid)
        s.case['checkpoints'].append(dict(n=s.count(),version=p['version'],decision=s.combat.engine.decision(st),**extract(st)))
        s.flush()
    mark()
    i=0; cancelled=False; asked=False; pauses=0
    while not p['ended']:
        st=s.state(sid); r=p['round']; d=s.combat.engine.decision(st)
        require(r<=18 or d['kind']=='resolution' or p['paused'],'no playing round 19')
        require(s.count()<s.budget,'test budget')
        if p['paused'] and pauses<2:
            pauses+=1
            time.sleep(4)
            q,req=s.send(c,p,action='continue',work_ref=p['work_ref'])
        elif p['confirmation'] and not p['paused']:
            if not cancelled and st['steps'][0]['kind']=='general_check' and st['steps'][0]['actor_ref']=='0' and p['confirmation'].get('modifiable',False):
                q,req=s.send(c,p,action='modify',message='',request_kind='action')
                cancelled=True
                s.case['checks'].append(dict(test='cancel',r=r,no_roll=p['rolls']==q['rolls'],cleared=not q['confirmation'],same_round=q['round']==r,unchanged=extract(st)==extract(s.state(sid))))
            else:q,req=s.confirm(c,p)
        elif not asked and r>=3 and p.get('can_question') and d['kind']=='action':
            q,req=s.question(c,p,'我先问一句，现在谁拿着旗，周衡和沈宁各在做什么？')
            asked=True
            after=s.state(sid)
            s.case['checks'].append(dict(test='question',r=r,unchanged=all(st[k]==after[k] for k in ['flow','actors','objects','rolls','steps','effects','situations','exchange','resolution'])))
        else:
            if i==0:line=START
            else:
                f=s.folder/f'choice_{i}.txt'
                s.case['waiting']=i;s.flush()
                print('WAIT',i,'round',r,'decision',d['kind'],flush=True)
                timeout=time.monotonic()+2100
                while not f.exists():
                    if time.monotonic()>timeout:raise TimeoutError('choice')
                    time.sleep(.4)
                line=f.read_text(encoding='utf-8-sig').strip()
                del s.case['waiting']
            i+=1
            if line=='/stop':raise RuntimeError('operator stop')
            if line=='/continue':q,req=s.send(c,p,action='continue',work_ref=p['work_ref'])
            elif line.startswith('/'):q,req=s.send(c,p,action=line[1:])
            else:q,req=s.send(c,p,message=line)
        if not q['paused']:pauses=0
        p=q;mark()
        require(comparable(c.get('/api/state').json())==comparable(p),'receipt vs persisted state')
    s.case["score"]=score(s.folder)
    before=s.count()
    s.replay(c,s.case['steps'][-1]['route'],req,p,sid)
    denial=c.post('/api/action',json={'command_id':'post_end','expected_version':p['version'],'action':'pass'})
    s.case['end_checks']=dict(replay=True,post_end=denial.status_code,unchanged=s.count()==before and comparable(c.get('/api/state').json())==comparable(p))
    require(p['conflict_ended'] and not p['allowed'] and not p['confirmation'] and not p['paused'] and denial.status_code==409 and s.case['end_checks']['unchanged'],'end status')
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--score',action='store_true')
    parser.add_argument('--budget',type=int)
    args=parser.parse_args()
    D=args.directory.resolve()
    if args.score:
        print(json.dumps(score(D),ensure_ascii=False,indent=2))
        sys.exit()
    if not args.budget or args.budget<1 or (D/'active.txt').exists():
        parser.error('Use a fresh directory and a positive --budget for live requests.')
    root=api.ROOT
    (D/'demos/combat/results/local').mkdir(exist_ok=True,parents=True)
    doc='demos/combat/docs/战斗Demo架构数据.json'
    (D/doc).parent.mkdir(exist_ok=True,parents=True)
    if not (D/doc).exists():shutil.copy2(root/doc,D/doc)
    assert load_settings().director.api_key and load_settings().director.base_url
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    api.ROOT=D
    s=api.Suite(port,args.budget,task='CHG409',require_active_match=False)
    api.ROOT=root
    s.before=sources()
    (D/'active.txt').write_text(s.folder.name,encoding='utf8')
    print(s.folder,flush=True)
    try:s.run_case('three_bells',lambda:main(s))
    finally:s.close()
    if not s.case['passed']:print(s.case['traceback'][-850:]);sys.exit(1)
