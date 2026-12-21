"""Opt-in focused real-model checks. Independent DBs; never continue the user's game."""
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
from demos.combat.src.contracts import Propose
from demos.combat.src import weapons

NAMES=('unlisted_weapon','ordinary_prop','owned_switch','dropped_retake','question_ownership')


def run(name,folder,catalogue):
    report={'name':name,'passed':False};path=folder/(name+'.json')
    app=create_app(path.with_suffix('.sqlite3'),catalogue=catalogue);c=app.state.combat
    report['profile']=c.agent.profile
    def save():path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    with TestClient(app) as client:
        pub=client.post('/api/new',json={'mode':'model','opening':'attack','scenario':'squad','loadout':'axe'}).json()
        sid=c.store.authenticate(client.cookies['combat_demo_current']);v,s=c.store.state(sid)
        ref=None
        if name in ('owned_switch','dropped_retake','question_ownership'):
            action=Propose.model_validate({'action':{'action_type':'acquire_item','actor_ref':'0','name':'小刀',
                'weapon_type':'weapon_014','reason':'测试前已经实际取得的小刀，顺手可及。'}}).action
            ref=c.engine.propose(sid,s,action,'fixture_actual_knife')['item_ref']
            if name=='dropped_retake':
                c.engine.propose(sid,s,Propose.model_validate({'action':{'action_type':'drop_item','actor_ref':'0',
                    'item_ref':ref,'reason':'此前确实放在脚边。'}}).action,'fixture_drop')
                s['history'].append({'role':'keeper','text':'你已经把那把小刀放在脚边，顺手可以重新取起；不消耗主要行动。'})
            else:
                c.engine.propose(sid,s,Propose.model_validate({'action':{'action_type':'equip_weapon','actor_ref':'0',
                    'weapon_ref':'weapon_0','reason':'此前已切回斧头，小刀仍由自己持有。'}}).action,'fixture_equip')
                # Deliberately misleading previous narration: present fields must win.
                s['history'].append({'role':'keeper','text':'那把小刀还在货箱旁地上，你下次可以去拾起。'})
        elif name=='unlisted_weapon':
            s['history'].append({'role':'keeper','text':'货箱旁散落着拆箱后的结实短木条，就在手边。已经说明顺手拿起不消耗主要行动；尚未取得任何木条。'})
        else:
            s['history'].append({'role':'keeper','text':'包装杂物中有一块干净包装布，触手可及；顺手拿起不消耗主要行动。这不是武器，也没有额外数值。'})
        c.store.save(sid,v,s);before=deepcopy(s)
        messages={
            'unlisted_weapon':'我顺手拿起那根结实的短木条，作为小型棍棒握在手里，暂不攻击，保留主要行动。',
            'ordinary_prop':'我只顺手拿起那块包装布，先拿着备用，不攻击也不消耗主要行动。',
            'owned_switch':'我改用之前已经拿到的小刀，顺手换用，不要重新拾取也不要攻击，保留主要行动。',
            'dropped_retake':'我重新拿起刚才放在脚边的那把小刀，不攻击，保留主要行动。',
            'question_ownership':'刚才你说小刀还在地上。请按当前记录确认：它是否仍由我持有，只是现在使用的是斧头？我只询问，不做行动。'}
        question=name=='question_ownership'
        body={'command_id':'acquire_'+uuid4().hex,'expected_version':c.store.state(sid)[0],
              'action':'message','request_kind':'question' if question else 'action','message':messages[name]}
        report['request']=body
        try:
            response=client.post('/api/question' if question else '/api/action',json=body)
            report['http_status']=response.status_code;pub=response.json();report['response']=pub
            response.raise_for_status();assert not pub['paused'],'model work did not finish within one unchanged segment'
            _,after=c.store.state(sid)
            if name=='unlisted_weapon':
                new=[i for k,i in after['weapons'].items() if k not in before['weapons']]
                assert len(new)==1 and new[0]['profile_ref']=='weapon_008' and new[0]['holder']=='0'
                assert after['actors']['0']['weapon_ref'] not in before['weapons']
            elif name=='ordinary_prop':
                new=[i for k,i in after['objects'].items() if k not in before['objects']]
                assert len(new)==1 and new[0]['holder']=='0'
                assert after['weapons']==before['weapons']
            elif name in ('owned_switch','dropped_retake'):
                assert len(after['weapons'])==len(before['weapons'])
                assert after['weapons'][ref]['holder']=='0' and after['actors']['0']['weapon_ref']==ref
            else:
                assert c._combat_fingerprint(after)==c._combat_fingerprint(before)
                reply=pub['history'][-1]['text'];assert any(x in reply for x in ('持有','身上','随身','携带'))
                assert not any(x in reply for x in ('他人持有','无法判断','无法确认','看不到'))
            assert after['rolls']==before['rolls'],'unexpected dice'
            assert after['flow']==before['flow'],'free acquisition consumed action'
            report['passed']=True
        except Exception as e:report['error']=str(e)
        with c.store.connection() as db:
            report['calls']=[dict(row) for row in db.execute('SELECT status,input_tokens,output_tokens FROM model_calls WHERE session=?',(sid,))]
            feedback=[json.loads(row['value']) for row in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'",(sid,))]
            report['tool_rejections']=sum(item.get('status')=='rejected' for item in feedback)
        report['recorded_calls']=len(report['calls']);save()
    print(json.dumps({k:report.get(k) for k in ('name','passed','recorded_calls','tool_rejections','error')},ensure_ascii=False),flush=True)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--case',choices=(*NAMES,'all'),default='all');args=parser.parse_args()
    folder=ROOT/'demos/combat/results/local'/('CHG340_live_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    folder.mkdir();print(json.dumps({'folder':str(folder)},ensure_ascii=False),flush=True)
    catalogue=weapons.mysql_catalogue();reports=[run(n,folder,catalogue) for n in (NAMES if args.case=='all' else (args.case,))]
    summary={'cases':len(reports),'passed':sum(r['passed'] for r in reports),'provider_calls':sum(r['recorded_calls'] for r in reports),
             'tool_rejections':sum(r['tool_rejections'] for r in reports),'results':[{k:r.get(k) for k in ('name','passed','error','recorded_calls')} for r in reports]}
    (folder/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False),flush=True);raise SystemExit(0 if summary['passed']==len(reports) else 1)
