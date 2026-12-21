"""Opt-in real HTTP/provider validation, isolated synthetic cookies and records."""
import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
from uuid import uuid4
import httpx
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from demos.combat.src.app import Agent,Store

def run(base,selection='probe'):
    run_id=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    target=Path(__file__).resolve().parents[1]/'results/local'/('CHG317_smoke_'+run_id+'.json')
    target.parent.mkdir(parents=True,exist_ok=True)
    report={'run_id':run_id,'source':'actual_http_and_provider','selection':selection,'cases':[]}
    with tempfile.TemporaryDirectory() as metadata:
        expected_profile=Agent(Store(Path(metadata)/'expected.sqlite3')).profile
    def save():
        target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    definitions={
        'probe':('duel','defend','我侧身躲开这一棍，先不反击。',False),
        'attack':('duel','attack','我用手里的短棍攻击拦路者。',False),
        'environment':('duel','defend','我借身旁货箱的遮挡侧身闪避这一棍。',False),
        'scope':('duel','attack','我用短棍挑飞他的武器，目标是夺械，不是打伤他。',False),
        'duel':('duel','attack','我用手里的短棍攻击拦路者。',True),
        'team':('team','attack','我用短棍攻击第一名拦路者，让周衡自行应对另一人。',True),
    }
    for name in ([selection] if selection!='all' else list(definitions)):
        scenario,opening,message,full=definitions[name]
        case={'name':name,'steps':[],'passed':False}
        report['cases'].append(case);save()
        with httpx.Client(base_url=base,timeout=1000,trust_env=False) as client:
            expected='combat-demo-'+json.loads((Path(__file__).resolve().parents[1]/'package.json').read_text(encoding='utf-8'))['version']
            health=client.get('/healthz').json()
            if health.get('protocol')!=expected or health.get('profile')!=expected_profile:
                raise RuntimeError('Service protocol does not match current source; no model test started')
            r=client.post('/api/new',json={'mode':'model','opening':opening,'scenario':scenario})
            r.raise_for_status();state=r.json();case['initial']=state;save()
            def send(action,**kwargs):
                nonlocal state
                command={'command_id':'live_'+uuid4().hex,'expected_version':state['version'],'action':action,**kwargs}
                route='/api/'+action if action in ('confirm','modify','continue') else '/api/action'
                print(json.dumps({'case':name,'sending':action,'version':state['version']},ensure_ascii=False),flush=True)
                response=client.post(route,json=command)
                step={'request':command,'status':response.status_code,'response':response.json()}
                case['steps'].append(step);save()
                response.raise_for_status();state=response.json()
                replay=client.post(route,json=command)
                current=client.get('/api/state').json()
                step['replay_equal']=replay.json()==state
                step['replay_no_calls']=current['model_calls']==state['model_calls']
                step['no_enemy_stats']=all('hp' not in a and 'brawl' not in a for a in state['actors'] if a['id']!='0')
                print(json.dumps({'case':name,'received':action,'calls':state['model_calls'],'paused':state['paused'],
                    'confirmation':state['confirmation']['kind'] if state['confirmation'] else None,'ended':state['ended']},ensure_ascii=False),flush=True)
                save()
                return state
            try:
                send('message',message=message)
                case['before_confirmation_no_rolls']=not state['rolls']
                if name=='scope':
                    case['unsupported_keeps_choice']=not state['confirmation'] and state['allowed']==case['initial']['allowed'] and not state['rolls']
                if name=='environment' and state['confirmation']:
                    case['environment_modifier']=state['confirmation']['bonus']>0 or state['confirmation']['penalty']>0
                resumed=0
                for n in range(80 if full else 6):
                    if state['paused']:
                        if resumed>=1:
                            break
                        resumed+=1
                        send('continue',work_ref=state['work_ref'])
                    elif state['confirmation']:
                        send('confirm',confirmation_ref=state['confirmation']['ref'])
                    elif not full or state['conflict_ended']:
                        break
                    elif 'dodge' in state['allowed']:
                        send('dodge')
                    elif 'attack' in state['allowed'] and state['targets']:
                        send('attack',target_ref=state['targets'][0]['ref'])
                    else:
                        break
                case['final']=state
                case['passed']=(not state['paused'] and case['before_confirmation_no_rolls'] and
                    all(s.get('replay_equal') and s.get('replay_no_calls') and s.get('no_enemy_stats') for s in case['steps']) and
                    (not full or state['conflict_ended']) and case.get('unsupported_keeps_choice',True) and case.get('environment_modifier',True))
            except Exception as error:
                case['error_type']=type(error).__name__
                case['final']=state
            save()
            print(json.dumps({'case':name,'passed':case['passed'],'calls':state['model_calls'],'steps':len(case['steps'])},ensure_ascii=False),flush=True)
    report['passed']=all(c['passed'] for c in report['cases'])
    save()
    print(json.dumps({'passed':report['passed'],'result_file':str(target)},ensure_ascii=False),flush=True)
    return report['passed']

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--url',default='http://127.0.0.1:15830')
    parser.add_argument('--case',choices=['probe','attack','environment','scope','duel','team','all'],default='probe')
    args=parser.parse_args()
    raise SystemExit(0 if run(args.url,args.case) else 1)
