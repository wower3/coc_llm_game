"""Opt-in actual-model pickup/equip and six-person confirmation checks."""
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
from demos.combat.tests.rules_audit import Audit

def run():
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    path=ROOT/'demos/combat/results/local'/('CHG332_live_squad_'+stamp+'.json')
    app=create_app(path.with_suffix('.sqlite3'),randbelow=lambda bound:bound-1);c=app.state.combat;before=Audit.hashes()
    report={'task':'CHG332','source':'actual_mysql_actual_model_private_six_actor_fixture_controlled_miss_dice','profile':c.agent.profile,'catalogue':c.catalogue.metadata(),'steps':[],'checks':{},'passed':False}
    def save():path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    def send(client,pub,action='message',**fields):
        body={'command_id':'squad_'+uuid4().hex,'expected_version':pub['version'],'action':action,**fields}
        route='/api/question' if fields.get('request_kind')=='question' else '/api/'+(action if action in ('confirm','modify','continue') else 'action')
        response=client.post(route,json=body);report['steps'].append({'request':body,'status':response.status_code,'response':response.json()});save()
        response.raise_for_status();pub=response.json();assert not pub['paused'];return pub,body
    with TestClient(app) as client:
        new=client.post('/api/new',json={'mode':'model','opening':'attack','scenario':'squad','loadout':'axe'});new.raise_for_status();pub=new.json()
        sid=c.store.authenticate(client.cookies['combat_demo_current'])
        try:
            s=c.store.state(sid)[1]
            assert len(s['actors'])==6 and s['actors']['0']['hp']==30
            assert sorted(a['hp'] for k,a in s['actors'].items() if k!='0')==[16,16,18,18,18]
            assert len(pub['targets'])==3 and not pub['rolls']
            report['checks']['six_actor_HP_and_targets']=True
            before_question=deepcopy(s)
            pub,body=send(client,pub,request_kind='question',message='先不行动：我身边有什么可以拿的武器？我手里现在用的是什么？')
            assert c._combat_fingerprint(before_question)==c._combat_fingerprint(c.store.state(sid)[1])
            assert client.post('/api/question',json=body).json()==pub
            report['checks']['question_preserves_ground_weapon']=True
            def to_action(pub):
                for _ in range(16):
                    if pub['allowed']==['attack','pass']:return pub
                    if pub['confirmation']:pub,_=send(client,pub,'confirm',confirmation_ref=pub['confirmation']['ref'])
                    else:
                        assert pub['allowed']==['dodge','fight_back'];pub,_=send(client,pub,'dodge')
                raise AssertionError('did not return to player active choice')
            pub,_=send(client,pub,message='我伸手拾起身旁货箱西侧地上的那把小刀，拿到手里。保留原来的斧头；这次只处理取用，不发起攻击。')
            s=c.store.state(sid)[1];knife_ref=s['actors']['0']['weapon_ref'];assert s['weapons'][knife_ref]['profile_ref']=='weapon_014' and s['weapons'][knife_ref]['holder']=='0' and s['weapons']['weapon_0']['holder']=='0'
            assert s['actors']['0']['weapon_ref']==knife_ref and pub['actors'][0]['attack_skill']['target']==60
            report['checks']['real_take_item_keeps_original_weapon']=True
            pub=to_action(pub)
            pub,_=send(client,pub,message='我保留已经拿到的小刀，改为使用自己持有的原来那把斧头；这次只换武器，不攻击。')
            s=c.store.state(sid)[1];assert s['actors']['0']['weapon_ref']=='weapon_0' and s['weapons'][knife_ref]['holder']=='0'
            assert pub['actors'][0]['attack_skill']['target']==20
            report['checks']['real_equip_back_to_axe20']=True
            pub=to_action(pub)
            pub,_=send(client,pub,message='我再改为使用已经持有的小刀，斧头仍然保留；这次只换武器，不攻击。')
            assert c.store.state(sid)[1]['actors']['0']['weapon_ref']==knife_ref and pub['actors'][0]['attack_skill']['target']==60
            report['checks']['real_equip_back_to_knife60']=True
            pub=to_action(pub)
            pub,_=send(client,pub,'attack',target_ref='1')
            assert pub['confirmation']['weapon_ref']==knife_ref and pub['confirmation']['target']==60
            s=c.store.state(sid)[1]
            assert s['steps'][0]['checks']['0']['base_damage']=='1d4' and s['steps'][0]['checks']['0']['impaling']
            report['checks']['actual_attack_uses_knife_damage_plan']=True
            report['final']=pub;report['passed']=True
        except Exception as e:report['error']={'type':type(e).__name__,'detail':str(e)}
        report.update(recorded_attempts=c.store.calls(sid),provider_attempts=c.store.calls(sid))
        with c.store.connection() as db:
            feedback=[json.loads(r['value']) for r in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'",(sid,))]
        report['tool_rejections']=sum(x['status']=='rejected' for x in feedback)
    report.update(runtime_hashes=before,runtime_unchanged=before==Audit.hashes());save()
    print(json.dumps({'file':str(path),'passed':report['passed'],'checks':report['checks'],'provider_attempts':report['provider_attempts'],'tool_rejections':report['tool_rejections'],'error':report.get('error')},ensure_ascii=False),flush=True)
    return report['passed'] and report['runtime_unchanged']

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true',required=True);parser.parse_args()
    raise SystemExit(0 if run() else 1)
