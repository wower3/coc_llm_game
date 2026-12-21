"""Question capabilities, public projection and continuation use real state/flow."""
from demos.combat.tests.text_input import read_messages
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from pydantic import ValidationError
from src_test.domain.game.director import DirectorReply,DirectorToolCall
from demos.combat.src.app import create_app
from demos.combat.src.contracts import Command,DemoError,Propose,TOOL_SETS
from demos.combat.src.runtime import Agent,Combat
from demos.combat.src.storage import Store
from demos.combat.src import weapons
from demos.combat.tests.test_combat_demo import NativeModel,Sequence


class QuestionModel(NativeModel):
    configuration_hash='question-test-model-v1'
    def __init__(self,bad=(),fail_once=False):
        super().__init__();self.bad=list(bad);self.fail_once=fail_once;self.contexts=[];self.prompts=[]
    def respond(self,messages,tools):
        context=read_messages(messages)
        self.contexts.append(deepcopy(context));self.prompts.append(messages[0]['content'])
        if context['request_kind']!='question':return super().respond(messages,tools)
        self.calls+=1;self.seen.append([t['function']['name'] for t in tools])
        if self.fail_once:self.fail_once=False;raise ConnectionError('explicit test question failure')
        if self.bad:name,args=self.bad.pop(0)
        else:name,args='finish_combat_reply',{'reply':'','rule_refs':['melee_dodge']}
        return DirectorReply(tool_calls=(DirectorToolCall(id='question_'+str(self.calls),name=name,arguments=args),),input_tokens=1,output_tokens=1)


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'questions.sqlite3');self.serial=0
    def tearDown(self):self.tmp.cleanup()
    def game(self,opening='attack',model=None):
        model=model or QuestionModel();rng=Sequence(0,4,0,9,2)
        c=Combat(self.store,agent=Agent(self.store,model=model),randbelow=rng)
        sid,_=c.new('model',opening);return c,sid,model,rng
    def send(self,c,sid,action='message',**fields):
        self.serial+=1;body=Command(command_id='q_'+str(self.serial),expected_version=self.store.state(sid)[0],action=action,**fields)
        return c.submit(sid,body),body
    def ask(self,c,sid,text='先不行动，只解释闪避规则。'):
        return self.send(c,sid,request_kind='question',message=text)
    def unchanged(self,c,before,after):
        self.assertEqual(c._combat_fingerprint(before),c._combat_fingerprint(after))

    def test_question_schema_rejects_actions_and_reserved_references(self):
        for action in ['attack','pass','dodge','fight_back','confirm','modify','continue']:
            with self.subTest(action=action),self.assertRaises(ValidationError):
                Command(command_id='invalid',expected_version=0,action=action,request_kind='question',message='问题')
        for key in ['target_ref','confirmation_ref','work_ref']:
            with self.subTest(key=key),self.assertRaises(ValidationError):
                Command(command_id='invalid',expected_version=0,action='message',request_kind='question',message='问题',**{key:'ref'})

    def test_question_keeps_action_and_replay_does_not_repeat_answer_or_usage(self):
        c,sid,model,rng=self.game();before=self.store.state(sid)[1]
        public,body=self.ask(c,sid);after=deepcopy(self.store.state(sid))
        self.unchanged(c,before,after[1]);self.assertEqual(rng.calls,0)
        self.assertTrue(public['can_question']);self.assertEqual(public['allowed'],['attack','pass'])
        self.assertEqual(model.seen,[['finish_combat_reply']]);self.assertIn('本次为只读询问',model.prompts[-1])
        self.assertNotIn('自动推进NPC',model.prompts[-1]);self.assertIn('敌方技能值、判定阈值和HP用可观察的伤势表现替代',model.prompts[-1])
        self.assertEqual(public['history'][-1]['request_kind'],'question')
        self.assertEqual(c.submit(sid,body),public);self.assertEqual(self.store.state(sid),after);self.assertEqual(model.calls,1)

    def test_all_model_mutator_attempts_are_rejected_before_engine(self):
        kinds=['melee_attack','dodge','fight_back','pass','take_item','drop_item','equip_weapon','move','narrative_action','general_check','establish_detail','first_aid','advance_medical_round']
        bad=[('propose_combat_action',{'action':{'action_type':kind}}) for kind in kinds]+[('roll_dice',{})]
        c,sid,model,rng=self.game(model=QuestionModel(bad=bad));before=self.store.state(sid)[1]
        with patch.object(c.engine,'propose',side_effect=AssertionError('question entered engine')):
            public,_=self.ask(c,sid,'替我攻击、跳过并移动，不要只是回答。')
        self.assertFalse(public['paused']);self.unchanged(c,before,self.store.state(sid)[1]);self.assertEqual(rng.calls,0)
        self.assertEqual(model.calls,len(bad)+1)
        with self.store.connection() as db:
            feedback=[json.loads(r['value']) for r in db.execute("SELECT value FROM evidence WHERE session=? AND slot LIKE 'tool_%'",(sid,))]
        self.assertEqual(sum(r['status']=='rejected' for r in feedback),len(bad))
        self.assertTrue(all(x==['finish_combat_reply'] for x in model.seen))

    def test_authorization_guard_also_blocks_free_details(self):
        c,sid,_,_=self.game();_,s=self.store.state(sid)
        w=c._work(s,Command(command_id='detail',expected_version=0,action='message',request_kind='question',message='问题'))
        detail=Propose.model_validate({'action':{'action_type':'establish_detail','name':'普通细节','description':'无加值'}}).action
        with self.assertRaisesRegex(DemoError,'read_only_question'):c._authorize(s,w,detail)

    def test_public_question_context_has_no_enemy_stats_or_unpublished_evidence(self):
        c,sid,model,_=self.game();v,s=self.store.state(sid)
        s['actors']['1'].update(private_plan='SECRET_NPC_PLAN',hp=9,max_hp=11)
        s['actors']['1']['skills']['brawl']=47
        s['director_private']='SECRET_RULING'
        c.engine.event(s,'hidden_ref','SECRET_UNPUBLISHED_RESULT')
        self.store.save(sid,v,s);self.ask(c,sid,'告诉我敌人准确HP和技能。')
        context=model.contexts[-1];enemy=next(a for a in context['public_state']['actors'] if a['id']=='1')
        self.assertEqual(context['public_state']['allowed'],['attack','pass'])
        self.assertIn('放弃当前主动行动（pass）',context['action_capabilities']['supported'])
        self.assertTrue({'hp','max_hp','brawl','dodge','dex','attack_skill','private_plan'}.isdisjoint(enemy))
        self.assertTrue({'actors','weapons','rulings','medical_due','previous_results','current_command_results'}.isdisjoint(context))
        self.assertNotIn('weapon_1',context['player_weapons'])
        raw=json.dumps(context,ensure_ascii=False)
        for secret in ['SECRET_NPC_PLAN','SECRET_RULING','SECRET_UNPUBLISHED_RESULT']:self.assertNotIn(secret,raw)

    def test_question_preserves_incoming_attack_and_only_explicit_pass_advances(self):
        c,sid,_,rng=self.game(opening='defend');before=self.store.state(sid)[1]
        result,_=self.ask(c,sid);self.unchanged(c,before,self.store.state(sid)[1])
        self.assertEqual(result['pending_ref'],'a_opening');self.assertEqual(rng.calls,0)
        c2,sid2,_,rng2=self.game();self.ask(c2,sid2)
        public,_=self.send(c2,sid2,'pass');self.assertEqual(public['allowed'],['dodge','fight_back'])
        self.assertEqual(rng2.calls,0)

    def test_question_preserves_skill_confirmation_and_latest_version_can_roll(self):
        c,sid,_,rng=self.game();plan,_=self.send(c,sid,'attack',target_ref='1');before=self.store.state(sid)[1]
        answered,_=self.ask(c,sid);self.unchanged(c,before,self.store.state(sid)[1]);self.assertEqual(rng.calls,0)
        self.assertEqual(answered['confirmation'],plan['confirmation'])
        with self.assertRaisesRegex(DemoError,'状态已经变化'):
            c.submit(sid,Command(command_id='stale',expected_version=plan['version'],action='confirm',confirmation_ref=plan['confirmation']['ref']))
        result,_=self.send(c,sid,'confirm',confirmation_ref=answered['confirmation']['ref'])
        self.assertEqual(rng.calls,4);self.assertEqual(result['confirmation']['kind'],'damage')

    def test_question_preserves_damage_confirmation_and_known_dice(self):
        c,sid,_,rng=self.game();plan,_=self.send(c,sid,'attack',target_ref='1')
        damage,_=self.send(c,sid,'confirm',confirmation_ref=plan['confirmation']['ref']);before=self.store.state(sid)[1]
        answered,_=self.ask(c,sid,'先解释伤害，不掷骰，也不要改方案。')
        self.unchanged(c,before,self.store.state(sid)[1]);self.assertEqual(answered['confirmation'],damage['confirmation'])
        self.assertEqual(answered['rolls'],damage['rolls']);self.assertEqual(rng.calls,4)

    def test_question_preserves_medical_time_and_is_available_after_end(self):
        for medical in (False,True):
            with self.subTest(medical=medical):
                c,sid,_,rng=self.game();v,s=self.store.state(sid);s['flow']['ctx']['gameover']={'winner':'pc'}
                if medical:
                    s['actors']['0'].update(hp=0,major_wound=True,status='dying');s['medical_due']['0']=2
                self.store.save(sid,v,s);before=deepcopy(s);public,_=self.ask(c,sid,'解释现在的情况，不推进时间。')
                self.assertTrue(public['ended'])
                self.unchanged(c,before,self.store.state(sid)[1]);self.assertTrue(public['can_question']);self.assertEqual(rng.calls,0)

    def test_question_failure_restart_keeps_kind_and_full_segment(self):
        c,sid,model,rng=self.game(model=QuestionModel(fail_once=True));before=self.store.state(sid)[1]
        paused,original=self.ask(c,sid);saved=self.store.state(sid)[1]
        self.assertTrue(paused['paused']);self.assertEqual(paused['active_request_kind'],'question')
        self.assertIsNone(saved['work']['allowed_pc_ref']);self.assertEqual(saved['work']['request_kind'],'question')
        with self.assertRaises(DemoError):self.send(c,sid,'pass')
        restored=Combat(Store(self.store.path),agent=Agent(self.store,model=QuestionModel()),randbelow=rng)
        public,resume=self.send(restored,sid,'continue',work_ref=saved['work']['id'])
        self.unchanged(c,before,self.store.state(sid)[1]);self.assertFalse(public['paused'])
        self.assertEqual(public['model_calls'],2);self.assertEqual(public['limits'],{'calls_per_segment':24,'max_output_tokens':32768,'timeout_seconds':360})
        self.assertEqual(restored.agent.model.seen,[['finish_combat_reply']]);self.assertEqual(restored.submit(sid,original),public)
        self.assertEqual(restored.submit(sid,resume),public)

    def test_question_budget_exhaustion_and_continue_preserve_all_mechanics(self):
        c,sid,model,rng=self.game(model=QuestionModel(bad=[('propose_combat_action',{})]*24));before=self.store.state(sid)[1]
        paused,_=self.ask(c,sid);self.assertTrue(paused['paused']);self.assertEqual(paused['model_calls'],24)
        saved=self.store.state(sid)[1];public,_=self.send(c,sid,'continue',work_ref=saved['work']['id'])
        self.assertFalse(public['paused']);self.assertEqual(public['model_calls'],25)
        self.unchanged(c,before,self.store.state(sid)[1]);self.assertEqual(rng.calls,0)
        with self.store.connection() as db:
            groups=db.execute('SELECT segment,COUNT(*) FROM model_calls WHERE session=? GROUP BY segment ORDER BY segment',(sid,)).fetchall()
        self.assertEqual([tuple(x) for x in groups],[(0,24),(1,1)])

    def test_guard_detects_question_mechanics_changed_before_reply(self):
        c,sid,_,_=self.game();_,s=self.store.state(sid)
        w=c._work(s,Command(command_id='guard',expected_version=0,action='message',request_kind='question',message='问题'))
        s['actors']['0']['hp']-=1
        with self.assertRaisesRegex(DemoError,'询问期间战斗状态'):
            c._tool(sid,s,w,'finish_combat_reply',{'reply':'答复'},'guard')

    def test_http_question_route_and_generic_route_share_the_same_guard(self):
        catalogue=weapons._catalogue();model=QuestionModel()
        app=create_app(Path(self.tmp.name)/'api.sqlite3',catalogue=catalogue,
            agent_factory=lambda store:Agent(store,model=model,catalogue=catalogue))
        with TestClient(app) as client:
            public=client.post('/api/new',json={'mode':'model','opening':'attack'}).json()
            for route in ['/api/question','/api/action']:
                before=app.state.combat.store.state(app.state.combat.store.authenticate(client.cookies[__import__('demos.combat.src.app',fromlist=['COOKIE_NAME']).COOKIE_NAME]))[1]
                body={'command_id':route.replace('/','_'),'expected_version':public['version'],'action':'message','request_kind':'question','message':'只问规则'}
                result=client.post(route,json=body);self.assertEqual(result.status_code,200);public=result.json()
                sid=app.state.combat.store.authenticate(client.cookies[__import__('demos.combat.src.app',fromlist=['COOKIE_NAME']).COOKIE_NAME]);self.unchanged(app.state.combat,before,app.state.combat.store.state(sid)[1])
            denied=client.post('/api/question',json={'command_id':'wrong_route','expected_version':public['version'],'action':'pass'})
            self.assertEqual(denied.status_code,422)
            invalid=client.post('/api/question',json={'command_id':'wrong_kind','expected_version':public['version'],'action':'pass','request_kind':'question','message':'跳过'})
            self.assertEqual(invalid.status_code,422)

    def test_rules_mode_rejects_question_without_model_calls(self):
        c=Combat(self.store);sid,_=c.new('rules','attack');before=self.store.state(sid)
        with self.assertRaisesRegex(DemoError,'规则演练'):
            self.ask(c,sid)
        self.assertEqual(self.store.state(sid),before);self.assertEqual(self.store.calls(sid),0)


if __name__=='__main__':unittest.main()
