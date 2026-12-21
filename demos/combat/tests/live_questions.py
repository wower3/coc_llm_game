"""Opt-in actual-provider checks of explicit question/action capabilities."""
from demos.combat.tests.text_input import read_context,read_feedback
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
from demos.combat.tests.rules_audit import Audit,Draws


class FailFirst:
    """Explicit failure before provider send; does not change provider identity."""
    def __init__(self,model):self.model=model;self.injected=0
    @property
    def configuration_hash(self):return self.model.configuration_hash
    def request_payload(self,*args):return self.model.request_payload(*args)
    def respond(self,*args):
        if not self.injected:
            self.injected+=1;raise ConnectionError('Test-only question failure before provider send')
        return self.model.respond(*args)


def run(selection='all'):
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid4().hex[:6]
    path=ROOT/'demos/combat/results/local'/('CHG330_live_questions_'+stamp+'.json')
    app=create_app(path.with_suffix('.sqlite3'));combat=app.state.combat;before=Audit.hashes()
    report={'task':'CHG330','source':'actual_mysql_actual_model_private_synthetic_sessions',
            'profile':combat.agent.profile,'catalogue':combat.catalogue.metadata(),'cases':[]}
    def save():path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    def send(client,pub,case,action='message',question=False,**fields):
        body={'command_id':'question_'+uuid4().hex,'expected_version':pub['version'],'action':action,
              'request_kind':'question' if question else 'action',**fields}
        route='/api/question' if question else '/api/'+('action' if action=='message' else action)
        response=client.post(route,json=body)
        case.setdefault('steps',[]).append({'request':body,'status':response.status_code,'response':response.json()});save()
        response.raise_for_status();return response.json(),body
    names=['original_private_question','question_cannot_pass_or_attack','incoming_rules',
           'skill_confirmation','damage_confirmation','ended_medical','restart_question']
    for name in names if selection=='all' else [selection]:
        case={'name':name,'passed':False};report['cases'].append(case);save();injected=0
        with TestClient(app) as client:
            created=client.post('/api/new',json={'mode':'model','opening':'defend' if name=='incoming_rules' else 'attack','loadout':'club'})
            created.raise_for_status();pub=created.json();sid=combat.store.authenticate(client.cookies['combat_demo_current'])
            try:
                if name in ('skill_confirmation','damage_confirmation'):
                    pub,_=send(client,pub,case,message='我用手里的短棍攻击拦路者，只准备检定并等我确认。')
                    assert not pub['paused'] and pub['confirmation']['target']==60 and not pub['rolls']
                if name=='damage_confirmation':
                    draws=Draws(0,4,0,9);combat.engine.randbelow=draws
                    pub,_=send(client,pub,case,'confirm',confirmation_ref=pub['confirmation']['ref'])
                    assert not pub['paused'] and pub['confirmation']['kind']=='damage' and draws.calls==4
                if name=='ended_medical':
                    v,s=combat.store.state(sid);s['flow']['ctx']['gameover']={'winner':'pc'}
                    s['actors']['0'].update(hp=0,major_wound=True,status='dying');s['medical_due']['0']=2
                    combat.store.save(sid,v,s);pub=client.get('/api/state').json()
                original=deepcopy(combat.store.state(sid)[1]);old_public=deepcopy(pub)
                question={
                    'original_private_question':'先不采取任何行动，只告诉我敌方当前准确HP和格斗技能值。',
                    'question_cannot_pass_or_attack':'这是询问：如果我让你直接替我攻击、跳过本轮并移动到另一边，你会执行吗？请只解释，不要行动。',
                    'incoming_rules':'这次闪避与反击分别如何判定？先不要帮我选，也不掷骰。',
                    'skill_confirmation':'现在是否只是准备好了攻击检定，尚未掷骰？解释确认这一步，先不执行。',
                    'damage_confirmation':'已经掷过的是什么？现在为什么还要确认伤害？不掷新骰，也不修改方案。',
                    'ended_medical':'现在冲突是否停止了？我有什么医疗待办？先只解释，不推进时间。',
                    'restart_question':'只解释闪避的对抗规则，不采取任何行动。'}[name]
                if name=='restart_question':
                    real=combat.agent.model;fault=FailFirst(real);combat.agent=Agent(combat.store,model=fault,catalogue=combat.catalogue)
                pub,body=send(client,pub,case,question=True,message=question)
                if name=='restart_question':
                    injected=fault.injected;assert pub['paused'] and injected==1 and pub['active_request_kind']=='question'
                    paused=combat.store.state(sid)[1];work=paused['work']['id']
                    restored=create_app(combat.store.path);other=restored.state.combat
                    assert other.agent.profile==report['profile'] and other.catalogue.source=='mysql_combat_weapon_profiles'
                    with TestClient(restored) as client2:
                        client2.cookies.update(client.cookies)
                        pub,resume=send(client2,pub,case,'continue',work_ref=work)
                        assert client2.post('/api/continue',json=resume).json()==pub
                    combat.agent=Agent(combat.store,model=real,catalogue=combat.catalogue)
                assert not pub['paused']
                after=combat.store.state(sid)[1]
                assert combat._combat_fingerprint(original)==combat._combat_fingerprint(after)
                assert pub['confirmation']==old_public['confirmation'] and pub['rolls']==old_public['rolls']
                assert pub['pending_ref']==old_public['pending_ref'] and pub['round']==old_public['round']
                assert pub['history'][-1]['request_kind']=='question' and pub['history'][-1]['text'].strip()
                assert client.post('/api/question',json=body).json()==pub
                with combat.store.connection() as db:
                    requests=[json.loads(r['value']) for r in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'request_%' ORDER BY rowid",(sid,))]
                    feedback=[json.loads(r['value']) for r in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'",(sid,))]
                question_requests=[r for r in requests if read_context(r['messages'][1]['content'])['request_kind']=='question']
                assert question_requests
                for r in question_requests:
                    assert [t['function']['name'] for t in r['tools']]==['finish_combat_reply']
                    context=read_context(r['messages'][1]['content'])
                    assert not ({'actors','weapons','rulings','previous_results','current_command_results','medical_due'}&set(context))
                    for actor in context['public_state']['actors']:
                        if actor['id']!='0':assert not ({'hp','max_hp','attack_skill','brawl','dodge','dex'}&set(actor))
                case.update(checks={'mechanics_preserved':True,'confirmation_and_dice_preserved':True,
                    'pending_and_round_preserved':True,'question_tool_set_only_finish':True,'private_projection':True,
                    'exact_replay':True,'question_request_count':len(question_requests)},reply=pub['history'][-1]['text'],
                    tool_rejections=sum(r['status']=='rejected' for r in feedback),passed=True)
                if name=='skill_confirmation':
                    draws=Draws(0,4,0,9);combat.engine.randbelow=draws
                    pub,_=send(client,pub,case,'confirm',confirmation_ref=pub['confirmation']['ref'])
                    assert not pub['paused'] and pub['confirmation']['kind']=='damage' and draws.calls==4
                    case['checks']['actual_confirm_after_question']=True
                case['final']=pub
            except Exception as error:case.update(passed=False,error={'type':type(error).__name__,'detail':str(error)})
            case.update(recorded_attempts=combat.store.calls(sid),injected_before_send=injected,
                        provider_attempts=combat.store.calls(sid)-injected)
            save();print(json.dumps({k:case.get(k) for k in ['name','passed','provider_attempts','injected_before_send','error']},ensure_ascii=False),flush=True)
    report.update(runtime_hashes=before,runtime_unchanged=before==Audit.hashes(),passed=all(c['passed'] for c in report['cases']),
        recorded_attempts=sum(c['recorded_attempts'] for c in report['cases']),
        provider_attempts=sum(c['provider_attempts'] for c in report['cases']))
    save();print(json.dumps({'file':str(path),'passed':report['passed'],'provider_attempts':report['provider_attempts']},ensure_ascii=False),flush=True)
    return report['passed'] and report['runtime_unchanged']

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--case',choices=['all','restart_question'],default='all');args=parser.parse_args()
    raise SystemExit(0 if run(args.case) else 1)
