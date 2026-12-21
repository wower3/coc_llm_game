"""Actual model + ASGI checks from explicit synthetic medical fixtures."""
import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app

def run():
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    base=Path(__file__).resolve().parents[1]/'results/local'
    app=create_app(base/('CHG323_followups_'+stamp+'.sqlite3'))
    report={'source':'actual_model_ASGI_synthetic_medical_fixture','cases':[]}
    for name,scenario,message in (
        ('dying_confirmation','duel','明确推进到下一轮末，进行我的濒死体质检定；不要擅自给我急救。'),
        ('ally_first_aid','team','周衡，请现在给我急救；不要推进到下个轮末。'),
        ('record_basis','duel','我借货箱闪避。请用刚才fixture_cover这条现场发生记录作为本次情境依据，先形成检定计划，等我确认。'),
    ):
        with TestClient(app) as client:
            client.post('/api/new',json={'mode':'model','opening':'defend' if name=='record_basis' else 'attack','scenario':scenario}).raise_for_status()
            combat=app.state.combat
            sid=combat.store.authenticate(client.cookies['combat_demo_current'])
            version,state=combat.store.state(sid)
            if name=='record_basis':
                combat.engine.event(state,'fixture_cover','已确认现场：你在货箱后，对方这一记挥击会被货箱限制角度，你可借此避开来袭。')
            else:
                state['actors']['0'].update(hp=0,status='dying',major_wound=True)
                state['flow']['ctx']['gameover']='pc' if scenario=='team' else 'enemy'
                state['medical_due']={'0':state['flow']['G']['round']+1}
            combat.store.save(sid,version,state)
            before=client.get('/api/state').json()
            body={'command_id':'medical_'+uuid4().hex,'expected_version':before['version'],'action':'message','message':message}
            r=client.post('/api/action',json=body);r.raise_for_status();after=r.json()
            case={'name':name,'fixture':'Explicit recent-result fixture' if name=='record_basis' else 'Explicitly constructed dying/ended state; not a naturally played battle', 'before':before,'after':after}
            if name=='dying_confirmation':
                case['passed']=not after['paused'] and after['confirmation'] and after['confirmation']['kind']=='dying' and not after['rolls']
                if case['passed']:
                    body={'command_id':'con_'+uuid4().hex,'expected_version':after['version'],'action':'confirm','confirmation_ref':after['confirmation']['ref']}
                    confirmed=client.post('/api/confirm',json=body);confirmed.raise_for_status()
                    case['confirmed']=confirmed.json()
                    case['passed']=len(case['confirmed']['rolls'])==1 and case['confirmed']['model_calls']==after['model_calls']
            elif name=='ally_first_aid':
                case['passed']=not after['paused'] and any(r['actor_ref']=='2' and r['label']=='急救' for r in after['rolls'])
            else:
                _,internal=combat.store.state(sid)
                used=any('fixture_cover' in c['basis_refs'] for c in internal['exchange']['circumstances']) if internal['exchange'] else False
                case['passed']=not after['paused'] and bool(after['confirmation']) and after['confirmation']['bonus']==1 and used and not after['rolls']
            report['cases'].append(case)
            print(json.dumps({'case':name,'passed':bool(case['passed']),'calls':after['model_calls']},ensure_ascii=False),flush=True)
    report['passed']=all(c['passed'] for c in report['cases'])
    target=base/('CHG323_followups_'+stamp+'.json')
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'passed':report['passed'],'result_file':str(target)},ensure_ascii=False),flush=True)
    return report['passed']

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true',required=True);parser.parse_args()
    raise SystemExit(0 if run() else 1)
