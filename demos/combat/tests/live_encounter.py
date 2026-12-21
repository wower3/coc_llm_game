"""Real-model/random-dice duel to conflict end, with a declared low-HP fixture."""
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.tests.rules_audit import Audit


def run():
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    target=ROOT/'demos/combat/results/local'/('CHG323_encounter_'+stamp+'.json')
    app=create_app(target.with_suffix('.sqlite3'));combat=app.state.combat
    report={'task':'CHG323','source':'actual_model_mysql_ASGI_and_actual_random_dice',
            'fixture_note':'Enemy initial/max HP6 for a short duel; no predetermined winner, dice or damage. Player follows attack/fight-back policy.',
            'source_hashes':Audit.hashes(),'steps':[],'passed':False}
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    with TestClient(app) as client:
        created=client.post('/api/new',json={'mode':'model','opening':'attack','loadout':'knife'})
        created.raise_for_status();sid=combat.store.authenticate(client.cookies['combat_demo_current'])
        version,state=combat.store.state(sid);state['actors']['1'].update(hp=6,max_hp=6)
        combat.store.save(sid,version,state);report['initial_internal']=state;public=client.get('/api/state').json();save()
        try:
            for index in range(60):
                if public['conflict_ended']:break
                if public['paused']:
                    action='continue';fields={'work_ref':public['work_ref']}
                elif public['confirmation']:
                    action='confirm';fields={'confirmation_ref':public['confirmation']['ref']}
                else:
                    _,current=combat.store.state(sid);decision=combat.engine.decision(current)
                    assert decision['controller']=='player'
                    action='message';fields={'message':'我用手中小刀反击这次攻击，等我确认。' if decision['kind']=='response' else '我用手中小刀攻击拦路者，等我确认。'}
                body={'command_id':'encounter_'+uuid4().hex,'expected_version':public['version'],'action':action,**fields}
                response=client.post('/api/'+('action' if action=='message' else action),json=body)
                step={'request':body,'status':response.status_code,'public':response.json()};report['steps'].append(step);save()
                response.raise_for_status();public=response.json();snapshot=combat.store.state(sid)
                replay=client.post('/api/'+('action' if action=='message' else action),json=body)
                step['replay_equal']=replay.status_code==200 and replay.json()==public and snapshot==combat.store.state(sid)
                assert step['replay_equal'];save()
                print(json.dumps({'step':index+1,'action':action,'round':public['round'],'calls':public['model_calls'],'conflict_ended':public['conflict_ended']},ensure_ascii=False),flush=True)
            _,final=combat.store.state(sid);report['final_internal']=final;report['final_public']=public
            initial_hp={k:a['hp'] for k,a in report['initial_internal']['actors'].items()};damage_received={k:0 for k in initial_hp}
            names={a['name']:key for key,a in final['actors'].items()}
            for result in final['results'].values():
                for roll in result['rolls']:
                    if roll['level']=='damage':
                        # Ordinary two-side fixture; the other participant receives it.
                        damage_received['1' if roll['actor_ref']=='0' else '0']+=roll['value']
            hp_consistent=all(final['actors'][key]['hp']==max(0,hp-damage_received[key]) for key,hp in initial_hp.items())
            report['checks']={'conflict_ended':public['conflict_ended'],'one_side_disabled':any(a['status']!='active' for a in final['actors'].values()),
                'hp_equals_persisted_damage':hp_consistent,'all_commands_replay_once':all(s['replay_equal'] for s in report['steps']),
                'no_incomplete_exchange':final['exchange'] is None,'runtime_unchanged':report['source_hashes']==Audit.hashes(),
                'mysql_source_pinned':final['catalogue']['source']=='mysql_combat_weapon_profiles'}
            report['model_calls']=combat.store.calls(sid);report['passed']=all(report['checks'].values())
        except Exception as error:
            report['error']={'type':type(error).__name__,'detail':str(error)};report['model_calls']=combat.store.calls(sid)
        save()
    print(json.dumps({'passed':report['passed'],'calls':report['model_calls'],'checks':report.get('checks'),'file':str(target),'error':report.get('error')},ensure_ascii=False),flush=True)
    return report['passed']


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--live',required=True,action='store_true');p.parse_args()
    raise SystemExit(0 if run() else 1)
