"""HTTP, restart and saved-evidence tests for new actions; no provider calls."""
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from demos.combat.src.app import COOKIE_NAME, create_app
from demos.combat.tests.native_input import call_action
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.src.contracts import Command, DemoError
from demos.combat.tests.test_squad import EquipmentModel
from demos.combat.tests.test_tactics import check


def reposition():
    return {'action_type':'narrative_action','actor_ref':'0','description':'退到周衡身后，由周衡接住正面威胁。',
            'uses_action':False}


class InterruptAfterAction(EquipmentModel):
    def __init__(self,actions=()):super().__init__(actions);self.interrupted=False
    def respond(self,messages,tools):
        if not self.actions and not self.interrupted:
            self.interrupted=True
            raise ConnectionError('test-only interruption after persisted action')
        return super().respond(messages,tools)


class RuntimeTacticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'runtime.sqlite3';self.store=Store(self.path);self.serial=0
        self.draws=0
        def draw(bound):self.draws+=1;return (1 if self.draws%2==0 else 0) if bound==10 else bound-1
        self.rng=draw
    def tearDown(self):self.tmp.cleanup()
    def combat(self,model):return Combat(self.store,agent=Agent(self.store,model=model),randbelow=self.rng)
    def send(self,c,sid,action='message',**fields):
        self.serial+=1
        cmd=Command(command_id='rt_'+str(self.serial),expected_version=self.store.state(sid)[0],action=action,message='按明确选择执行。' if action=='message' else '',**fields)
        return c.submit(sid,cmd),cmd
    def test_free_action_is_saved_once_then_returns_unspent_choice(self):
        model=EquipmentModel([reposition()]);c=self.combat(model);sid,_=c.new('model','attack','squad')
        flow=deepcopy(self.store.state(sid)[1]['flow']);pub,cmd=self.send(c,sid)
        self.assertFalse(pub['paused']);self.assertEqual(str(pub['history']).count('由周衡接住正面威胁'),1)
        self.assertEqual(self.store.state(sid)[1]['flow'],flow)
        before=self.store.state(sid);calls=model.calls
        self.assertEqual(c.submit(sid,cmd),pub);self.assertEqual(before,self.store.state(sid));self.assertEqual(model.calls,calls)
        self.assertEqual(self.draws,0)
    def test_free_action_cannot_be_followed_by_unchosen_pass_or_attack(self):
        c=self.combat(EquipmentModel());sid,_=c.new('model','attack','squad');s=self.store.state(sid)[1]
        w=c._work(s,Command(command_id='free',expected_version=0,action='message',message='只轻挪半步'))
        call_action(c,sid,s,w,({'action':reposition()})['action'],'free_step')
        self.assertTrue(w['player_action_used'])
        for action in ({'action_type':'pass','actor_ref':'0'},
                       {'action_type':'melee_attack','actor_ref':'0','target_ref':'1','weapon_ref':'weapon_0'}):
            with self.assertRaisesRegex(DemoError,'pending_player_choice'):
                call_action(c,sid,s,w,({'action':action})['action'],'extra')
        self.assertEqual(c.engine.decision(s)['actor_ref'],'0')
    def test_paused_after_acquisition_restart_keeps_inventory_and_exact_resume_receipts(self):
        action={'action_type':'acquire_item','actor_ref':'0','name':'包装布','weapon_type':None,
                'reason':'顺手取用。'}
        c=self.combat(InterruptAfterAction([action]));sid,_=c.new('model','attack','squad')
        paused,original=self.send(c,sid);self.assertTrue(paused['paused']);self.assertIn('包装布',str(paused['objects']))
        saved=self.store.state(sid)[1];flow=deepcopy(saved['flow']);rolls=deepcopy(saved['rolls']);calls=self.store.calls(sid)
        restored=self.combat(EquipmentModel());self.assertEqual(c.agent.profile,restored.agent.profile)
        done,resume=self.send(restored,sid,'continue',work_ref=paused['work_ref'])
        self.assertFalse(done['paused']);self.assertEqual(done['objects'],paused['objects'])
        self.assertEqual(self.store.state(sid)[1]['flow'],flow);self.assertEqual(self.store.state(sid)[1]['rolls'],rolls)
        self.assertGreater(self.store.calls(sid),calls)
        self.assertEqual(restored.submit(sid,resume),done);self.assertEqual(restored.submit(sid,original),done)
    def test_general_confirmation_restart_and_question_preserve_card(self):
        c=self.combat(EquipmentModel([check()]));sid,_=c.new('model','attack','squad')
        planned,_=self.send(c,sid);self.assertEqual(planned['confirmation']['kind'],'general_check');self.assertEqual(self.draws,0)
        restarted=self.combat(EquipmentModel());self.assertEqual(c.agent.profile,restarted.agent.profile)
        before=self.store.state(sid)[1]
        answer,_=self.send(restarted,sid,request_kind='question')
        self.assertEqual(answer['confirmation'],planned['confirmation'])
        self.assertEqual(c._combat_fingerprint(before),c._combat_fingerprint(self.store.state(sid)[1]))
        done,confirm=self.send(restarted,sid,'confirm',confirmation_ref=answer['confirmation']['ref'])
        self.assertEqual(len(done['rolls']),1);self.assertNotIn('situations',done)
        self.assertEqual(restarted.submit(sid,confirm),done);self.assertEqual(self.draws,2)
    def test_generic_modify_uses_action_wording_and_no_cost_or_dice(self):
        c=self.combat(EquipmentModel([check(uses_action=True)]));sid,_=c.new('model','attack','squad')
        flow=deepcopy(self.store.state(sid)[1]['flow']);plan,_=self.send(c,sid)
        done,_=self.send(c,sid,'modify')
        self.assertIsNone(done['confirmation']);self.assertEqual(done['allowed'],['attack','pass'])
        self.assertEqual(done['history'][-1]['text'],'已撤回刚才的行动检定方案，现在可以重新选择行动。')
        self.assertEqual(self.store.state(sid)[1]['flow'],flow);self.assertEqual(self.draws,0)
    def test_http_commit_failure_does_not_reroll_or_duplicate_result(self):
        model=EquipmentModel([check()])
        app=create_app(self.path,catalogue=self.combat(model).catalogue,
                       agent_factory=lambda store:Agent(store,model=model),randbelow=self.rng)
        with TestClient(app) as client:
            pub=client.post('/api/new',json={'mode':'model','opening':'attack','scenario':'squad'}).json()
            request={'command_id':'plan','expected_version':pub['version'],'action':'message','message':'翻越货箱'}
            plan=client.post('/api/action',json=request).json()
            request={'command_id':'confirm','expected_version':plan['version'],'action':'confirm','confirmation_ref':plan['confirmation']['ref']}
            store=app.state.combat.store
            with patch.object(store,'save',side_effect=sqlite3.OperationalError('injected before state commit')):
                failed=client.post('/api/confirm',json=request)
            self.assertEqual(failed.status_code,503);self.assertEqual(self.draws,2)
            saved=client.get('/api/state').json()
            self.assertTrue(saved['confirmation']['roll_saved'])
            self.assertFalse(saved['confirmation']['modifiable'])
            self.assertEqual(saved['rolls'],[])
            for i,message in enumerate(('', '改个行动')):
                edit={**request,'action':'modify','command_id':f'cancel_{i}','message':message}
                self.assertEqual(client.post('/api/modify',json=edit).status_code,409)
            self.assertEqual(client.get('/api/state').json(),saved)
            done=client.post('/api/confirm',json=request)
            self.assertEqual(done.status_code,200);self.assertEqual(self.draws,2)
            self.assertEqual(len(done.json()['rolls']),1);self.assertNotIn('situations',done.json())
            self.assertEqual(client.post('/api/confirm',json=request).json(),done.json())
            sid=store.authenticate(client.cookies[COOKIE_NAME])
            state=store.state(sid)[1]
            self.assertEqual(sum(check()['success_description'] in row['text']
                                 for row in state['results'].values()),1)
            self.assertNotIn(check()['failure_description'],str(state['results']))
    def test_old_protocol_is_not_resigned_or_advanced(self):
        c=self.combat(EquipmentModel());sid,_=c.new('model','attack','squad');v,s=self.store.state(sid)
        s['protocol']='combat-demo-0.6.0';self.store.save(sid,v,s);before=self.store.state(sid)
        with self.assertRaisesRegex(DemoError,'不一致'):self.send(c,sid)
        self.assertEqual(self.store.state(sid),before);self.assertEqual(self.draws,0)


if __name__=='__main__':unittest.main()
