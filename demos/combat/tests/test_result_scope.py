"""Result boundaries across real commands, confirmation, modification and restart."""
from demos.combat.tests.text_input import read_messages
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from demos.combat.src.contracts import Command,DemoError,Propose
from demos.combat.src.runtime import Agent,Combat
from demos.combat.src.storage import Store
from demos.combat.tests.test_combat_demo import NativeModel,Sequence


class InspectModel(NativeModel):
    def __init__(self):super().__init__();self.contexts=[]
    def respond(self,messages,tools):
        context=read_messages(messages)
        self.contexts.append(deepcopy(context))
        return super().respond(messages,tools)


class ResultScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'scope.sqlite3');self.serial=0
    def tearDown(self):self.tmp.cleanup()
    def game(self,*,opening='attack',model=None):
        rng=Sequence(9,9,9,9)
        combat=Combat(self.store,agent=Agent(self.store,model=model) if model else None,randbelow=rng)
        sid,_=combat.new('model' if model else 'rules',opening)
        return combat,sid,rng
    def send(self,c,sid,action,**kwargs):
        self.serial+=1
        command=Command(command_id='scope_'+str(self.serial),expected_version=self.store.state(sid)[0],action=action,**kwargs)
        return c.submit(sid,command),command
    def history(self,sid,text='此前发生的独立事件。'):
        version,state=self.store.state(sid)
        state['results']['prior']={'id':'prior','text':text,'rolls':[]};state['events'].append('prior')
        self.store.save(sid,version,state)

    def test_opening_declaration_is_previous_not_new(self):
        c,sid,_=self.game(opening='defend');_,s=self.store.state(sid)
        w=c._work(s,Command(command_id='ask',expected_version=0,action='message',message='解释规则'))
        context=c.context(s,w)
        self.assertEqual([r['id'] for r in context['previous_results']],s['events'])
        self.assertEqual(context['current_command_results'],[])
        self.assertEqual(context['pending_decision'],c.engine.decision(s))
        self.assertNotIn('recent_results',context);self.assertNotIn('decision',context)

    def test_tool_feedback_contains_only_that_proposals_new_results(self):
        c,sid,_=self.game();self.history(sid);_,s=self.store.state(sid)
        w=c._work(s,Command(command_id='attack',expected_version=1,action='attack',target_ref='1'))
        action=Propose.model_validate({'action':{'action_type':'melee_attack','actor_ref':'0','target_ref':'1','weapon_ref':'weapon_0'}}).action
        reply=c.engine.propose(sid,s,action,'scope_declare')
        self.assertEqual(reply['result_refs'],s['events'][1:])
        context=c.context(s,w)
        self.assertEqual([r['id'] for r in context['previous_results']],['prior'])
        self.assertEqual([r['id'] for r in context['current_command_results']],reply['result_refs'])

    def test_return_modify_and_repeat_attack_does_not_repeat_old_declaration(self):
        c,sid,rng=self.game();first,_=self.send(c,sid,'attack',target_ref='1')
        old=deepcopy(self.store.state(sid)[1]['events']);old_reply=first['history'][-1]
        modified,modify_command=self.send(c,sid,'modify')
        self.assertEqual(modified['history'][-1]['text'],'已撤回刚才的攻击方案，现在可以重新选择行动。')
        self.assertIsNone(self.store.state(sid)[1]['exchange'])
        self.assertEqual(modified['allowed'],['attack','pass'])
        self.assertEqual(c.submit(sid,modify_command),modified)
        start=len(self.store.state(sid)[1]['events'])
        second,_=self.send(c,sid,'attack',target_ref='1');s=self.store.state(sid)[1]
        new=[s['results'][r]['text'] for r in s['events'][start:]]
        self.assertEqual(second['history'][-1]['text'],'\n\n'.join(new))
        self.assertEqual(second['history'][-1]['text'].count('声明近战攻击'),1)
        self.assertEqual(s['events'][:len(old)],old);self.assertIn(old_reply,second['history'])
        self.assertEqual(len(s['events']),len(set(s['events'])));self.assertEqual((rng.calls,len(second['rolls'])),(0,0))

    def test_confirmation_results_are_not_lost_before_npc_advance(self):
        c,sid,rng=self.game();self.history(sid)
        attack,_=self.send(c,sid,'attack',target_ref='1');before=len(self.store.state(sid)[1]['events'])
        result,command=self.send(c,sid,'confirm',confirmation_ref=attack['confirmation']['ref']);s=self.store.state(sid)[1]
        expected='\n\n'.join(s['results'][r]['text'] for r in s['events'][before:])
        self.assertEqual(result['history'][-1]['text'],expected)
        self.assertIn('掷出',expected);self.assertIn('声明近战攻击',expected);self.assertNotIn('此前发生',expected)
        self.assertEqual((rng.calls,len(result['rolls'])),(4,2));self.assertEqual(result['allowed'],['dodge','fight_back'])
        saved=deepcopy(s);self.assertEqual(c.submit(sid,command),result);self.assertEqual(self.store.state(sid)[1],saved)

    def test_empty_current_results_describe_confirmation_not_old_npc_attack(self):
        c,sid,rng=self.game(opening='defend');old=deepcopy(self.store.state(sid)[1]['events'])
        first,_=self.send(c,sid,'dodge');modified,_=self.send(c,sid,'modify')
        self.assertEqual(modified['history'][-1]['text'],'已撤回你的闪避方案，请重新选择如何回应这次攻击。')
        self.assertEqual(self.store.state(sid)[1]['exchange']['id'],'a_opening')
        second,_=self.send(c,sid,'dodge')
        self.assertEqual(second['history'][-1]['text'],'检定计划已准备，请确认当前步骤。')
        self.assertEqual(self.store.state(sid)[1]['events'],old)
        self.assertNotEqual(first['confirmation']['ref'],second['confirmation']['ref']);self.assertEqual(rng.calls,0)

    def test_modify_fight_back_keeps_one_incoming_attack_and_invalidates_old_card(self):
        c,sid,rng=self.game(opening='defend')
        first,_=self.send(c,sid,'fight_back');modified,command=self.send(c,sid,'modify')
        state=self.store.state(sid)[1]
        self.assertEqual(modified['history'][-1]['text'],'已撤回你的反击方案，请重新选择如何回应这次攻击。')
        self.assertEqual(modified['allowed'],['dodge','fight_back'])
        self.assertEqual(state['exchange']['id'],'a_opening');self.assertIsNone(state['exchange']['response'])
        self.assertEqual(state['events'],['a_opening_declaration'])
        with self.assertRaisesRegex(DemoError,'stale_confirmation'):
            self.send(c,sid,'confirm',confirmation_ref=first['confirmation']['ref'])
        self.assertEqual(c.submit(sid,command),modified);self.assertEqual(rng.calls,0)

    def test_damage_waiting_message_cannot_revoke_confirmed_hit_or_reroll(self):
        c,sid,_=self.game();rng=Sequence(0,4,0,9);c.engine.randbelow=rng
        plan,_=self.send(c,sid,'attack',target_ref='1')
        result,command=self.send(c,sid,'confirm',confirmation_ref=plan['confirmation']['ref'])
        self.assertEqual(result['decision'],'伤害来源已确定，请确认本次伤害骰。')
        self.assertEqual(result['confirmation']['kind'],'damage');self.assertFalse(result['confirmation']['modifiable'])
        saved=deepcopy(self.store.state(sid))
        with self.assertRaisesRegex(DemoError,'already_resolved'):self.send(c,sid,'modify')
        self.assertEqual(self.store.state(sid),saved);self.assertEqual(c.submit(sid,command),result)
        self.assertEqual((len(result['rolls']),rng.calls),(2,4))

    def test_restart_continue_keeps_pre_pause_boundary_and_exact_replays(self):
        c,sid,rng=self.game();self.history(sid)
        original=c._rules_call;calls=0
        def disconnect(state,work):
            nonlocal calls
            calls+=1
            if calls==2:raise DemoError('test-only interrupted rules callback',503)
            return original(state,work)
        with patch.object(c,'_rules_call',side_effect=disconnect):paused,command=self.send(c,sid,'attack',target_ref='1')
        self.assertTrue(paused['paused']);saved=self.store.state(sid)[1];work=deepcopy(saved['work'])
        self.assertEqual(work['result_event_start'],1);self.assertGreater(len(saved['events']),1)
        restored=Combat(Store(self.store.path),randbelow=rng)
        complete,resume=self.send(restored,sid,'continue',work_ref=work['id']);s=self.store.state(sid)[1]
        self.assertFalse(complete['paused']);self.assertEqual(complete['model_calls'],0)
        self.assertEqual(complete['history'][-1]['text'],'\n\n'.join(s['results'][r]['text'] for r in s['events'][1:]))
        self.assertNotIn('此前发生',complete['history'][-1]['text']);self.assertEqual(rng.calls,0)
        self.assertEqual(restored.submit(sid,command),complete);self.assertEqual(restored.submit(sid,resume),complete)

    def test_model_receives_confirmed_results_and_history_separately(self):
        model=InspectModel();c,sid,rng=self.game(model=model);self.history(sid)
        attack,_=self.send(c,sid,'attack',target_ref='1');before=len(self.store.state(sid)[1]['events'])
        self.send(c,sid,'confirm',confirmation_ref=attack['confirmation']['ref']);s=self.store.state(sid)[1]
        current=model.contexts[-1]
        self.assertEqual([r['id'] for r in current['current_command_results']],s['events'][before:])
        self.assertEqual([r['id'] for r in current['previous_results']],s['events'][:before])
        self.assertTrue(any(r['rolls'] for r in current['current_command_results']))
        self.assertEqual(current['pending_decision'],c.engine.decision(s));self.assertEqual(rng.calls,4)

    def test_no_new_result_question_keeps_old_pending_and_result_history(self):
        model=InspectModel();c,sid,rng=self.game(opening='defend',model=model);before=self.store.state(sid)[1]
        result,_=self.send(c,sid,'message',message='只解释，不作出游戏行动。');after=self.store.state(sid)[1]
        self.assertEqual(c.engine.decision(before),c.engine.decision(after));self.assertEqual(before['events'],after['events'])
        self.assertEqual(model.contexts[-1]['current_command_results'],[]);self.assertEqual(rng.calls,0)
        self.assertNotIn('声明近战攻击',result['history'][-1]['text'])

    def test_result_boundary_is_validated_and_current_results_not_history_windowed(self):
        c,sid,_=self.game();_,s=self.store.state(sid)
        w=c._work(s,Command(command_id='many',expected_version=0,action='message',message='读取结果'))
        for n in range(30):c.engine.event(s,'new_'+str(n),'已保存结果'+str(n))
        self.assertEqual(len(c.context(s,w)['current_command_results']),30)
        w['result_event_start']=31
        with self.assertRaises(DemoError):c.context(s,w)


if __name__=='__main__':unittest.main()
