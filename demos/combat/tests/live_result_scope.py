"""Opt-in MySQL/actual-model checks for command result boundaries only."""
from demos.combat.tests.text_input import read_messages
import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.src.runtime import Agent
from demos.combat.tests.live_integration import DisconnectOnce
from demos.combat.tests.rules_audit import Audit,Draws


def run(task='CHG328',selection='all'):
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    target=ROOT/'demos/combat/results/local'/(task+'_live_results_'+stamp+'.json')
    app=create_app(target.with_suffix('.sqlite3'));combat=app.state.combat;before=Audit.hashes()
    report={'task':task,'source':'actual_mysql_actual_model_ASGI_private_synthetic_sessions',
            'profile':combat.agent.profile,'catalogue':combat.catalogue.metadata(),'cases':[]}
    def save():target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    def request(client,public,action,case,**fields):
        body={'command_id':'scope_'+uuid4().hex,'expected_version':public['version'],'action':action,**fields}
        route='/api/action' if action in ('attack','message') else '/api/'+action
        response=client.post(route,json=body)
        case.setdefault('steps',[]).append({'request':body,'status':response.status_code,'response':response.json()});save()
        response.raise_for_status();return response.json(),body
    def contexts(c,sid):
        with c.store.connection() as db:
            saved=db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'request_%' ORDER BY rowid",(sid,)).fetchall()
        result=[]
        for row in saved:
            payload=json.loads(row['value']);context=read_messages(payload['messages'])
            result.append(context)
        return result
    names=('modify_then_confirm','defense_modify','waiting_damage','restart_result_boundary') if selection=='all' else (selection,)
    for name in names:
        case={'name':name,'passed':False};report['cases'].append(case);save();injected=0
        with TestClient(app) as client:
            created=client.post('/api/new',json={'mode':'model','opening':'defend' if name=='defense_modify' else 'attack',
                'loadout':'club' if name=='waiting_damage' else 'axe'});created.raise_for_status();public=created.json()
            sid=combat.store.authenticate(client.cookies['combat_demo_current'])
            version,s=combat.store.state(sid)
            combat.engine.event(s,'prior_result','此前已经确认：调查员曾观察过巷口，但本次尚未攻击。')
            combat.store.save(sid,version,s);public=client.get('/api/state').json()
            try:
                if name=='modify_then_confirm':
                    public,_=request(client,public,'message',case,message='我用斧头攻击拦路者，只声明攻击并准备检定，等我确认。')
                    assert not public['paused'] and public['confirmation']['target']==20
                    old=list(combat.store.state(sid)[1]['events'])
                    public,_=request(client,public,'modify',case)
                    assert public['history'][-1]['text']=='已撤回刚才的攻击方案，现在可以重新选择行动。'
                    assert combat.store.state(sid)[1]['exchange'] is None
                    public,_=request(client,public,'message',case,message='我重新选择用这把斧头攻击，等我确认；刚才已经返回修改，没有掷骰或造成伤害。')
                    assert not public['paused'] and public['confirmation']['target']==20 and not public['rolls']
                    s=combat.store.state(sid)[1];cursor=len(s['events']);current=contexts(combat,sid)[-1]
                    assert [r['id'] for r in current['previous_results']]==old
                    assert len(current['current_command_results'])==1
                    assert not ({r['id'] for r in current['previous_results']}&{r['id'] for r in current['current_command_results']})
                    draws=Draws(9,9,9,9);combat.engine.randbelow=draws
                    public,body=request(client,public,'confirm',case,confirmation_ref=public['confirmation']['ref'])
                    assert not public['paused'] and len(public['rolls'])==2 and draws.calls==4
                    current=contexts(combat,sid)[-1];s=combat.store.state(sid)[1]
                    assert [r['id'] for r in current['current_command_results']]==s['events'][cursor:]
                    assert any(r['rolls'] for r in current['current_command_results'])
                    assert current['pending_decision']==combat.engine.decision(s)
                    assert client.post('/api/confirm',json=body).json()==public
                    case['checks']={'previous_and_current_disjoint':True,'modified_plan_never_rolled':True,
                        'confirmation_results_retained_before_npc_processing':True,'two_actual_skill_rolls':True,'confirm_replay_equal':True}
                elif name=='defense_modify':
                    original_attack=combat.store.state(sid)[1]['exchange']['id']
                    public,_=request(client,public,'message',case,message='我选择闪避当前这次攻击，只准备检定，等我确认。')
                    assert not public['paused'] and public['confirmation']['target']==45 and not public['rolls']
                    public,_=request(client,public,'modify',case)
                    assert public['history'][-1]['text']=='已撤回你的闪避方案，请重新选择如何回应这次攻击。'
                    assert combat.store.state(sid)[1]['exchange']['id']==original_attack
                    public,_=request(client,public,'message',case,message='我改用手里的斧头反击刚才那次攻击，请准备检定并等我确认。')
                    assert not public['paused'] and public['confirmation']['target']==20 and not public['rolls']
                    state=combat.store.state(sid)[1]
                    assert state['exchange']['id']==original_attack and state['exchange']['response']=='fight_back'
                    assert len([r for r in state['events'] if r.endswith('_declaration')])==1
                    case['checks']={'dodge_withdrawal_message':True,'same_attack_reference_after_modify':True,
                        'one_enemy_declaration':True,'new_fight_back_uses_axe20':True,'no_dice':True}
                elif name=='waiting_damage':
                    public,_=request(client,public,'message',case,message='我用手里的短棍攻击拦路者，只准备检定，等我确认。')
                    assert not public['paused'] and public['confirmation']['target']==60
                    draws=Draws(0,4,0,9);combat.engine.randbelow=draws
                    public,body=request(client,public,'confirm',case,confirmation_ref=public['confirmation']['ref'])
                    assert not public['paused'] and public['confirmation']['kind']=='damage'
                    assert public['decision']=='命中结果已确定，请确认伤害骰。'
                    before_state=combat.store.state(sid)
                    invalid={'command_id':'revoke_'+uuid4().hex,'expected_version':public['version'],'action':'modify'}
                    rejected=client.post('/api/modify',json=invalid)
                    case['steps'].append({'request':invalid,'status':rejected.status_code,'response':rejected.json()})
                    assert rejected.status_code==409 and combat.store.state(sid)==before_state
                    assert client.post('/api/confirm',json=body).json()==public and draws.calls==4
                    case['checks']={'damage_waiting_message':True,'modify_rejected_after_hit':True,
                        'two_skill_rolls_preserved':len(public['rolls'])==2,'confirm_replay_equal':True}
                else:
                    real=combat.agent.model;flaky=DisconnectOnce(real);combat.agent=Agent(combat.store,model=flaky,catalogue=combat.catalogue)
                    public,body=request(client,public,'message',case,message='我用斧头攻击拦路者，准备检定后等我确认。')
                    injected=flaky.injected
                    assert public['paused'] and injected==1 and not public['rolls']
                    _,paused=combat.store.state(sid);saved_cursor=paused['work']['result_event_start'];work=paused['work']['id']
                    assert saved_cursor==1 and len(paused['events'])>saved_cursor
                    restored_app=create_app(combat.store.path);restored=restored_app.state.combat
                    assert restored.catalogue.source=='mysql_combat_weapon_profiles' and restored.agent.profile==report['profile']
                    with TestClient(restored_app) as client2:
                        client2.cookies.update(client.cookies)
                        public,resume=request(client2,public,'continue',case,work_ref=work)
                        assert not public['paused'] and public['confirmation']['target']==20 and not public['rolls']
                        current=contexts(restored,sid)[-1];s=restored.store.state(sid)[1]
                        assert [r['id'] for r in current['current_command_results']]==s['events'][saved_cursor:]
                        assert [r['id'] for r in current['previous_results']]==['prior_result']
                        assert client2.post('/api/action',json=body).json()==public
                        assert client2.post('/api/continue',json=resume).json()==public
                    combat.agent=Agent(combat.store,model=real,catalogue=combat.catalogue)
                    case['checks']={'saved_cursor':saved_cursor,'mysql_reloaded_same_profile':True,
                        'unpublished_results_retained_after_restart':True,'both_commands_replay_equal':True,'no_dice':True}
                case['passed']=True;case['final']=public
            except Exception as error:case['error']={'type':type(error).__name__,'detail':str(error)}
            case['recorded_attempts']=combat.store.calls(sid);case['provider_attempts']=case['recorded_attempts']-injected
            save();print(json.dumps({'case':name,'passed':case['passed'],'attempts':case['recorded_attempts'],'provider':case['provider_attempts'],'error':case.get('error')},ensure_ascii=False),flush=True)
    report.update(runtime_hashes=before,runtime_unchanged=before==Audit.hashes(),
        passed=all(c['passed'] for c in report['cases']),
        recorded_attempts=sum(c['recorded_attempts'] for c in report['cases']),
        provider_attempts=sum(c['provider_attempts'] for c in report['cases']))
    save();print(json.dumps({'file':str(target),'passed':report['passed'],'provider_attempts':report['provider_attempts']},ensure_ascii=False),flush=True)
    return report['passed'] and report['runtime_unchanged']


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--task',default='CHG328');parser.add_argument('--case',choices=['all','modify_then_confirm','defense_modify','waiting_damage','restart_result_boundary'],default='all')
    args=parser.parse_args();raise SystemExit(0 if run(args.task,args.case) else 1)
