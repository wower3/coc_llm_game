"""Opt-in actual-model source/skill/pickup and injected disconnect recovery."""
import argparse
from copy import deepcopy
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.src.runtime import Agent
from demos.combat.src import weapons
from demos.combat.catalogue.definitions import digest
from demos.combat.tests.rules_audit import Audit


class DisconnectOnce:
    def __init__(self,model):self.model=model;self.attempts=0;self.forwarded=0;self.injected=0
    @property
    def configuration_hash(self):return getattr(self.model,'configuration_hash',type(self.model).__name__)
    def request_payload(self,*args):return self.model.request_payload(*args)
    def respond(self,*args):
        self.attempts+=1
        if self.attempts==2:
            self.injected+=1;raise ConnectionError('Explicit test-only disconnect before sending second request')
        self.forwarded+=1;return self.model.respond(*args)


def run(selection):
    local=ROOT/'demos/combat/results/local'
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    target=local/('CHG323_live_integration_'+stamp+'.json')
    app=create_app(target.with_suffix('.sqlite3'));combat=app.state.combat
    before_hashes=Audit.hashes()
    report={'task':'CHG323','source':'actual_mysql_actual_model_ASGI_synthetic_approved_state_changes_or_explicit_transport_fault',
            'profile':combat.agent.profile,'catalogue':combat.catalogue.metadata(),'cases':[]}
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    def request(client,public,action,case,**fields):
        body={'command_id':'integration_'+uuid4().hex,'expected_version':public['version'],'action':action,**fields}
        response=client.post('/api/'+('action' if action=='message' else action),json=body)
        case.setdefault('steps',[]).append({'request':body,'status':response.status_code,'response':response.json()});save()
        return response,body
    for name in (['skill_change','pickup_attack','restore'] if selection=='all' else [selection]):
        case={'name':name,'passed':False};report['cases'].append(case);save()
        with TestClient(app) as client:
            created=client.post('/api/new',json={'mode':'model','opening':'attack','loadout':'axe' if name!='pickup_attack' else 'club'})
            created.raise_for_status();public=created.json();sid=combat.store.authenticate(client.cookies['combat_demo_current'])
            version,state=combat.store.state(sid)
            state['positions']={'west':'平坦空地西侧','east':'平坦空地东侧','door':'出口'};state['objects']={}
            state['actors']['0']['skills'].update(brawl=80,axe=20)
            if name=='pickup_attack':state['weapons']['floor_axe']=weapons.make_item('weapon_011',None,position_ref='west',catalogue=combat.catalogue)
            combat.store.save(sid,version,state);public=client.get('/api/state').json()
            try:
                if name=='skill_change':
                    response,_=request(client,public,'message',case,message='我用手中的斧头攻击，只形成正确检定计划，等我确认。')
                    response.raise_for_status();public=response.json();assert public['confirmation']['target']==20
                    version,state=combat.store.state(sid);state['actors']['0']['skills']['axe']=35;state['actors']['0']['revision']+=1
                    combat.store.save(sid,version,state);public=client.get('/api/state').json()
                    before=combat.store.state(sid)
                    rejected,_=request(client,public,'confirm',case,confirmation_ref=public['confirmation']['ref'])
                    assert rejected.status_code==409 and combat.store.state(sid)==before
                    response,_=request(client,public,'modify',case);response.raise_for_status();public=response.json()
                    response,_=request(client,public,'message',case,message='我仍用这把斧头攻击，请按当前人物技能重新形成计划，等我确认。')
                    response.raise_for_status();public=response.json()
                    assert not public['paused'] and public['confirmation']['target']==35 and not public['rolls']
                    case['checks']={'initial_target':20,'updated_target':35,'old_confirmation_rejected_without_dice':True}
                elif name=='pickup_attack':
                    response,_=request(client,public,'message',case,message='我捡起脚边的斧头握在手里，暂时不攻击；不要把手边物件写成已经攻击。')
                    response.raise_for_status();public=response.json();_,actual=combat.store.state(sid)
                    assert actual['weapons']['floor_axe']['holder']=='0' and actual['actors']['0']['weapon_ref']=='floor_axe'
                    decision=combat.engine.decision(actual)
                    message='我用刚捡起的斧头反击这次来袭，等我确认。' if decision['kind']=='response' else '我用刚捡起的斧头攻击拦路者，等我确认。'
                    response,_=request(client,public,'message',case,message=message)
                    response.raise_for_status();public=response.json()
                    assert not public['paused'] and public['confirmation']['weapon_ref']=='floor_axe' and public['confirmation']['target']==20
                    case['checks']={'picked_up_and_equipped':True,'new_weapon_skill':'axe','target':20,'decision_after_pickup':decision['kind']}
                else:
                    real=combat.agent.model;flaky=DisconnectOnce(real)
                    combat.agent=Agent(combat.store,model=flaky,catalogue=combat.catalogue)
                    assert combat.agent.profile==report['profile']
                    response,original_body=request(client,public,'message',case,message='我用手中的斧头攻击，只形成检定计划，等我确认。')
                    response.raise_for_status();public=response.json()
                    assert public['paused'] and flaky.injected==1 and not public['rolls']
                    version,paused=combat.store.state(sid);work=paused['work']['id'];cookies=client.cookies
                    records=combat.catalogue.records()
                    for p in records:
                        if p['weapon_id']=='weapon_008':p['damage_formula']='1d6+1';p.pop('record_sha256');p['record_sha256']=digest(p)
                    changed=weapons.Catalogue(records,source='explicit_mismatch_fixture_not_written_to_mysql')
                    mismatch_app=create_app(combat.store.path,catalogue=changed)
                    with TestClient(mismatch_app) as wrong:
                        wrong.cookies.update(cookies)
                        rejected,_=request(wrong,public,'continue',case,work_ref=work)
                        assert rejected.status_code==409 and combat.store.state(sid)==(version,paused)
                    restored_app=create_app(combat.store.path)
                    assert restored_app.state.combat.catalogue.source=="mysql_combat_weapon_profiles"
                    assert restored_app.state.combat.catalogue.sha256==combat.catalogue.sha256
                    restored=restored_app.state.combat
                    with TestClient(restored_app) as same:
                        same.cookies.update(cookies)
                        response,continue_body=request(same,public,'continue',case,work_ref=work)
                        response.raise_for_status();public=response.json()
                        assert not public['paused'] and public['confirmation']['target']==20 and not public['rolls']
                        assert public['limits']=={'max_output_tokens':32768,'timeout_seconds':360,'calls_per_segment':24}
                        replay=same.post('/api/continue',json=continue_body);assert replay.status_code==200 and replay.json()==public
                        original_replay=same.post('/api/action',json=original_body);assert original_replay.status_code==200 and original_replay.json()==public
                        _,after=restored.store.state(sid)
                        declarations=[r for r in after['results'] if r.endswith('_declaration')]
                        assert len(declarations)==1 and public['model_calls']>=3
                    case['checks']={'injected_before_provider_send':1,'forwarded_before_restart':flaky.forwarded,
                                    'new_profile_rejected_unchanged':True,'same_profile_restarted_and_resumed':True,'restart_reloaded_mysql':True,
                                    'one_original_declaration':True,'complete_original_limits_preserved':True,'both_replays_equal':True}
                    combat.agent=Agent(combat.store,model=real,catalogue=combat.catalogue)
                case['passed']=True;case['final']=public
            except Exception as error:case['error']={'type':type(error).__name__,'detail':str(error)}
            case['recorded_attempts']=combat.store.calls(sid)
            case['provider_attempts']=case['recorded_attempts']-(1 if name=='restore' and case.get('checks',{}).get('injected_before_provider_send') else 0)
            save();print(json.dumps({'case':name,'passed':case['passed'],'attempts':case['recorded_attempts'],'error':case.get('error')},ensure_ascii=False),flush=True)
    report['runtime_unchanged']=before_hashes==Audit.hashes();report['passed']=all(c['passed'] for c in report['cases']) and report['runtime_unchanged']
    report['recorded_attempts']=sum(c['recorded_attempts'] for c in report['cases']);report['provider_attempts']=sum(c['provider_attempts'] for c in report['cases']);save()
    print(json.dumps({'passed':report['passed'],'file':str(target),'recorded_attempts':report['recorded_attempts'],'provider_attempts':report['provider_attempts']},ensure_ascii=False),flush=True)
    return report['passed']


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true',required=True);parser.add_argument('--case',choices=['all','skill_change','pickup_attack','restore'],default='all');args=parser.parse_args()
    raise SystemExit(0 if run(args.case) else 1)
