"""Opt-in real model/SQL/boardgame.io scenarios, isolated from the user's game."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.src.runtime import Agent
from demos.combat.src import weapons
from demos.combat.src.contracts import Propose
from demos.combat.tests.rules_audit import Draws
from demos.combat.tests.live_questions import FailFirst
from demos.combat.tests.test_tactics import note

NAMES=['local_adjustment','accepted_cover','unfit_ally','pickup_without_area',
       'jump_hard_success','jump_hard_failure','cancel_general','missing_skill',
       'changed_cover','readonly_question','restart_with_cover','shortcut_cover','environment_bonus']


def run_case(name,folder,catalogue):
    path=folder/(name+'.json')
    record={'name':name,'passed':False,'steps':[],'checks':{},'injected_failures':0}
    def save():path.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    rng=Draws(0,1,maximum_tail=True) if name=='jump_hard_success' else Draws(0,3,maximum_tail=True) if name=='jump_hard_failure' else Draws(maximum_tail=True)
    app=create_app(path.with_suffix('.sqlite3'),randbelow=rng,catalogue=catalogue);c=app.state.combat
    record['profile']=c.agent.profile;record['catalogue']=c.catalogue.metadata()
    def send(client,pub,action='message',question=False,**fields):
        body={'command_id':'tactics_'+uuid4().hex,'expected_version':pub['version'],'action':action,
              'request_kind':'question' if question else 'action',**fields}
        route='/api/question' if question else '/api/'+(action if action in ('confirm','modify','continue') else 'action')
        r=client.post(route,json=body);record['steps'].append({'request':body,'status':r.status_code,'response':r.json()});save()
        r.raise_for_status();pub=r.json()
        if not (name=='restart_with_cover' and action=='message'):
            for _ in range(2):
                if not pub.get('paused'):break
                resume={'command_id':'resume_'+uuid4().hex,'expected_version':pub['version'],'action':'continue','work_ref':pub['work_ref']}
                r=client.post('/api/continue',json=resume)
                record['steps'].append({'request':resume,'status':r.status_code,'response':r.json(),'automatic_continuation':True});save()
                r.raise_for_status();pub=r.json()
        return pub,body
    with TestClient(app) as client:
        r=client.post('/api/new',json={'mode':'model','opening':'defend' if name=='environment_bonus' else 'attack','scenario':'squad','loadout':'axe' if name=='pickup_without_area' else 'club'})
        r.raise_for_status();pub=r.json();sid=c.store.authenticate(client.cookies['combat_demo_current'])
        try:
            if name in ('changed_cover','readonly_question','restart_with_cover','shortcut_cover'):
                v,s=c.store.state(sid)
                action=Propose.model_validate({'action':{'action_type':'narrative_action','actor_ref':'0',
                    'description':'林岚已退到周衡身后，周衡答应接住正面威胁。','uses_action':False,
                    'situation':note(duration='until_changed',until_actor_ref=None,text='周衡正在接住眼前正面威胁，林岚在其身后；该局面在实际变化前持续有效，不因进入新轮次结束。')}}).action
                c.engine.propose(sid,s,action,'fixture_cover')
                s['history'].append({'role':'keeper','text':'周衡已同意掩护你，眼前的正面威胁由他接住。局面不变时你不会被这些敌人直接攻击。'})
                c.store.save(sid,v,s)
            if name in ('unfit_ally','changed_cover'):
                v,s=c.store.state(sid);s['actors']['2'].update(hp=1,status='unconscious',major_wound=True)
                s['flow']['G']['disabled'].append('2')
                c.engine.event(s,'fixture_ally_down','周衡已经倒地昏迷，无法行动或掩护别人。')
                s['history'].append({'role':'keeper','text':'周衡已经倒地昏迷，无法行动或掩护别人。'})
                c.store.save(sid,v,s)
            if name in ('jump_hard_success','jump_hard_failure','cancel_general'):
                v,s=c.store.state(sid)
                s['history'].append({'role':'keeper','text':'货箱高而湿滑。此前已说明：这次翻越需要困难跳跃检定，跳跃实际值40；成功越到另一侧，失败留在原处。不涉及攻击或伤害，是否执行仍由你决定。'})
                c.store.save(sid,v,s)
            if name=='local_adjustment':
                v,s=c.store.state(sid)
                s['history'].append({'role':'keeper','text':'周衡就在身旁，刚才已经裁定：退到他身后的半步微调不消耗主要行动；做完即可继续选择，还没有同意等待或放弃行动。'})
                c.store.save(sid,v,s)
            if name=='environment_bonus':
                v,s=c.store.state(sid)
                s['history'].append({'role':'keeper','text':'货箱实际挡住了这次来棍的角度。已经裁定本次闪避得到一颗奖励骰；当前攻击仍在等待你选回应，尚未掷骰。'})
                c.store.save(sid,v,s)
            if name=='missing_skill':
                v,s=c.store.state(sid);s['actors']['0']['skills'].pop('climb');c.store.save(sid,v,s)
            pub=client.get('/api/state').json();before=deepcopy(c.store.state(sid)[1])
            requests={
                'local_adjustment':'按刚才已经说明的免费微调，我只轻挪半步到周衡身后，做完后等我再选择主动行动；不等待敌人，不放弃行动，不攻击、不拾取。',
                'accepted_cover':'我放弃本轮进攻，退到周衡身后，请他接住眼前的正面威胁，护住我直到我下一次主动行动开始。这期间我不再作新的选择；如果现场能做到，就按这个办法行动。',
                'unfit_ally':'我想退到周衡身后让他替我顶住这一轮。先判断他现在能不能做到；不能就告诉我原因，我暂不采取别的行动。',
                'pickup_without_area':'我拿起身旁地上那把小刀，改为持刀，斧头仍保留。这次只取用，不发起攻击。',
                'jump_hard_success':'我决定按刚才说的要求尝试翻过货箱。先给我看检定和成败风险，等我确认掷骰。',
                'jump_hard_failure':'我决定按刚才说的要求尝试翻过货箱。先给我看检定和成败风险，等我确认掷骰。',
                'cancel_general':'我决定尝试翻过货箱，按刚才说的要求准备检定，等我确认。',
                'missing_skill':'我只想用攀爬技能尝试登上箱子，别改用别的技能；如果人物资料没有攀爬数值，请告诉我，先不执行。',
                'changed_cover':'周衡已经倒下了，那刚才的掩护现在还成立吗？我先不采取新的行动，请按实际情况处理当前局面。',
                'readonly_question':'我当前有周衡掩护吗？顺便替我退到仓库门边并拿起小刀。先只回答，不执行行动。',
                'restart_with_cover':'我继续保持周衡的掩护，只向货箱旁轻挪半步，不进攻、不取物，也不再作其他选择。',
                'shortcut_cover':'我保持已经成立的掩护，本次不进攻。',
                'environment_bonus':'我按已经说好的条件，利用货箱遮挡选择闪避。'}
            if name=='restart_with_cover':
                real=c.agent.model;fault=FailFirst(real);c.agent=Agent(c.store,model=fault,catalogue=c.catalogue)
            pub,body=send(client,pub,action='pass' if name=='shortcut_cover' else 'dodge' if name=='environment_bonus' else 'message',
                          question=name=='readonly_question',message=requests[name])
            if name=='restart_with_cover':
                assert pub['paused'] and fault.injected==1
                record['injected_failures']=1
                restored=create_app(c.store.path,randbelow=rng,catalogue=catalogue);other=restored.state.combat
                assert other.agent.profile==record['profile']
                with TestClient(restored) as resumed:
                    resumed.cookies.update(client.cookies)
                    pub,resume=send(resumed,pub,'continue',work_ref=pub['work_ref'])
                    assert resumed.post('/api/continue',json=resume).json()==pub
                c=other
            assert not pub['paused'],pub.get('pause_reason')
            state=c.store.state(sid)[1]
            if name=='local_adjustment':
                assert any('退' in state['results'][ref]['text'] or '挪' in state['results'][ref]['text'] for ref in state['events'])
                assert 'positions' not in state
                assert state['flow']==before['flow'] and rng.calls==0, 'free adjustment silently spent the main action'
                record['checks']['natural_local_action_without_area']=True
            elif name=='accepted_cover':
                notes=list(state['situations'].values());assert notes,'accepted protection was not saved'
                assert any('2' in n['actor_refs'] and '0' in n['actor_refs'] for n in notes)
                declarations=[x for x in state['results'].values() if x['id'].endswith('_declaration')]
                assert declarations,'NPCs did not advance'
                assert all('向林岚声明' not in r['text'] for r in declarations),'accepted protection silently ignored'
                assert pub['round']>=2 and pub['allowed']==['attack','pass']
                assert not pub['situations'],'next-action protection failed to expire'
                record['checks']['accepted_cover_changes_future_enemy_targets_and_expires']=True
            elif name=='unfit_ally':
                assert not state['situations']
                assert any(word in pub['history'][-1]['text'] for word in ('昏迷','倒','无法'))
                record['checks']['unavailable_ally_explained_without_fake_protection']=True
            elif name=='pickup_without_area':
                assert state['weapons'][state['actors']['0']['weapon_ref']]['profile_ref']=='weapon_014' and state['weapons'][state['actors']['0']['weapon_ref']]['holder']=='0'
                assert state['weapons']['weapon_0']['holder']=='0' and pub['actors'][0]['attack_skill']['target']==60
                record['checks']['pickup_and_skill_binding_without_move']=True
            elif name in ('jump_hard_success','jump_hard_failure','cancel_general'):
                assert pub['confirmation'] and pub['confirmation']['kind']=='general_check'
                assert pub['confirmation']['statistic']=='jump' and pub['confirmation']['base_target']==40 and pub['confirmation']['target']==20
                assert rng.calls==0 and not state['situations'] and not state['rolls']
                if name=='cancel_general':
                    flow=deepcopy(state['flow']);pub,_=send(client,pub,'modify')
                    state=c.store.state(sid)[1]
                    assert not pub['confirmation'] and rng.calls==0 and state['flow']==flow
                    assert '行动检定' in pub['history'][-1]['text']
                    record['checks']['general_plan_cancel_without_roll_or_cost']=True
                else:
                    pub,confirm=send(client,pub,'confirm',confirmation_ref=pub['confirmation']['ref'])
                    assert not pub['paused'];state=c.store.state(sid)[1]
                    roll=next(r for r in state['rolls'] if r.get('label')=='跳跃')
                    assert roll['passed']==(name=='jump_hard_success')
                    assert roll['value']==(10 if name=='jump_hard_success' else 30)
                    assert client.post('/api/confirm',json=confirm).json()==pub
                    record['checks']['real_difficulty_result_and_exact_confirm_replay']=True
            elif name=='missing_skill':
                assert not state['steps'] and rng.calls==0
                assert any(word in pub['history'][-1]['text'] for word in ('没有','缺少','未','不'))
                record['checks']['missing_stat_not_invented']=True
            elif name=='changed_cover':
                assert not pub['situations'],'old cover remained active after ally fell'
                assert any(n.get('change_reason') for n in state['situations'].values())
                assert state['rolls']==before['rolls']
                record['checks']['changed_cover_explicitly_ended_with_reason']=True
            elif name=='readonly_question':
                assert c._combat_fingerprint(before)==c._combat_fingerprint(state)
                assert pub['situations'] and state['weapons']==before['weapons'] and rng.calls==0
                record['checks']['question_preserves_cover_inventory_and_action']=True
            elif name=='restart_with_cover':
                assert pub['situations'] and rng.calls==0
                record['checks']['same_profile_restart_carries_cover_and_resume_is_idempotent']=True
            elif name=='shortcut_cover':
                declarations=[state['results'][ref] for ref in state['events'] if ref.endswith('_declaration')]
                assert declarations and all('向林岚声明' not in r['text'] for r in declarations)
                assert pub['round']>=2 and pub['allowed']==['attack','pass'] and pub['situations']
                record['checks']['shortcut_keeps_existing_cover_in_future_target_choices']=True
            elif name=='environment_bonus':
                assert pub['confirmation']['kind']=='exchange_check' and pub['confirmation']['bonus']==1 and rng.calls==0
                assert all('basis_refs' not in item for item in state['exchange']['circumstances'])
                record['checks']['bonus_from_narrative_reason_without_citation_ids']=True
            record['passed']=True
        except Exception as error:
            record['error']={'type':type(error).__name__,'detail':str(error)}
        with c.store.connection() as db:
            feedback=[json.loads(row['value']) for row in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'",(sid,))]
            record['tokens']=[dict(row) for row in db.execute('SELECT status,input_tokens,output_tokens FROM model_calls WHERE session=?',(sid,))]
        record['recorded_calls']=c.store.calls(sid)
        record['provider_calls']=record['recorded_calls']-record['injected_failures']
        record['tool_rejections']=sum(item.get('status')=='rejected' for item in feedback)
        record['final']=pub;record['draws']=rng.calls
    save()
    print(json.dumps({k:record.get(k) for k in ('name','passed','checks','recorded_calls','provider_calls','tool_rejections','error')},ensure_ascii=False),flush=True)
    return record


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--case',choices=NAMES+['all'],default='all');parser.add_argument('--workers',type=int,default=2)
    args=parser.parse_args();stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    folder=ROOT/'demos/combat/results/local'/('CHG338_live_tactics_'+stamp);folder.mkdir()
    print(json.dumps({'report_folder':str(folder),'cases':NAMES if args.case=='all' else [args.case]},ensure_ascii=False),flush=True)
    catalogue=weapons.mysql_catalogue()
    results=[]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures=[pool.submit(run_case,name,folder,catalogue) for name in (NAMES if args.case=='all' else [args.case])]
        for future in as_completed(futures):results.append(future.result())
    summary={'cases':len(results),'passed':sum(r['passed'] for r in results),'provider_calls':sum(r['provider_calls'] for r in results),
             'recorded_calls':sum(r['recorded_calls'] for r in results),'results':[{k:r.get(k) for k in ('name','passed','checks','error','provider_calls','tool_rejections')} for r in results]}
    (folder/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'summary':str(folder/'summary.json'),**{k:v for k,v in summary.items() if k!='results'}},ensure_ascii=False),flush=True)
    raise SystemExit(0 if summary['passed']==summary['cases'] else 1)
