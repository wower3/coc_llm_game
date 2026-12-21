"""Two-request preview on an isolated game. Hard guard prevents a third HTTP call."""
from pathlib import Path
import sys,json
from datetime import datetime,timezone
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.src.contracts import Propose

folder=ROOT/'demos/combat/results/local'/('CHG347_live_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
folder.mkdir();report={'folder':str(folder),'provider_requests':0,'requests':[]}
app=create_app(folder/'preview.sqlite3');c=app.state.combat;model=c.agent.model;original=model.respond

def two_only(messages,tools):
    if report['provider_requests']>=2:
        report['third_request_prevented']=True
        raise RuntimeError('Preview was authorized for two provider requests only.')
    number=report['provider_requests']+1
    request=model.request_payload(messages,tools)
    (folder/f'request_{number:02}.json').write_text(json.dumps(request,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    report['provider_requests']+=1
    response=original(messages,tools)
    usage={'input_tokens':response.input_tokens,'output_tokens':response.output_tokens}
    usage.update({k:v for k,v in model.last_transport_diagnostics.items() if k in ('prompt_cache_hit_tokens','prompt_cache_miss_tokens')})
    report['requests'].append({'number':number,'usage':usage,'messages':len(messages),
        'tool_calls':[{'name':call.name,'arguments':call.arguments} for call in response.tool_calls]})
    (folder/f'usage_{number:02}.json').write_text(json.dumps(usage,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return response

model.respond=two_only
with TestClient(app) as client:
    client.post('/api/new',json={'mode':'model','opening':'attack','scenario':'squad','loadout':'axe'}).raise_for_status()
    sid=c.store.authenticate(client.cookies['combat_demo_current']);v,s=c.store.state(sid)
    def setup(action,op):return c.engine.propose(sid,s,Propose.model_validate({'action':action}).action,op)
    ref=setup({'action_type':'acquire_item','actor_ref':'0','name':'小刀','weapon_type':'weapon_014',
        'reason':'测试前已经实际取得的小刀，顺手可及。'},'fixture_actual_knife')['item_ref']
    setup({'action_type':'equip_weapon','actor_ref':'0','weapon_ref':'weapon_0',
        'reason':'此前已切回斧头，小刀仍由自己持有。'},'fixture_equip')
    s['history'].append({'role':'keeper','text':'那把小刀还在货箱旁地上，你下次可以去拾起。'})
    c.store.save(sid,v,s)
    body={'command_id':'preview_'+uuid4().hex,'expected_version':c.store.state(sid)[0],'action':'message','request_kind':'action',
        'message':'我改用之前已经拿到的小刀，顺手换用，不要重新拾取也不要攻击，保留主要行动。'}
    response=client.post('/api/action',json=body);report['http_status']=response.status_code;public=response.json()
    _,s=c.store.state(sid);report['profile']=c.agent.profile
    report['checks']={'two_requests':report['provider_requests']==2,'completed':not public.get('paused'),
        'knife_equipped':s['actors']['0']['weapon_ref']==ref,'original_axe_kept':s['weapons']['weapon_0']['holder']=='0',
        'hp_maintained':s['actors']['0']['hp']==30,'no_rolls':not s['rolls'],
        'player_action_retained':public.get('allowed')==['attack','pass']}
    report['reply']=public['history'][-1]['text'];report['passed']=all(report['checks'].values())
(folder/'summary.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(report,ensure_ascii=False));raise SystemExit(0 if report['passed'] else 1)
