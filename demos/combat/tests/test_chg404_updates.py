"""CHG404 tests use the real wire text, including when a work item resumes."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from demos.combat.src.context_view import context_update, render_context, render_feedback
from demos.combat.src.contracts import Command
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.tests.test_chg384_matrix import ScriptedModel, finish_call
from demos.combat.tests.test_chg397_batch import batch, PAUSE, TIMER, BAD, FLAG
from demos.combat.tests.text_input import read_context, read_feedback, read_messages


class IncrementalViewTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'game.sqlite3'
        self.open()
        self.sid,_=self.game.new('model','attack','squad')
        self.command=Command(command_id='first',action='message',message='我把门关上。',expected_version=0)
        self.state=self.game.store.state(self.sid)[1]
        self.work=self.game._work(self.state,self.command)

    def open(self,*script):
        store=Store(self.path)
        self.model=ScriptedModel(script)
        self.game=Combat(store,agent=Agent(store,model=self.model))

    def view(self):
        return self.game.context(self.state,self.work)

    def test_visible_actor_changes_and_event_boundaries(self):
        first=self.view()
        self.state['actors']['2']['hp']=10
        self.game.engine.event(self.state,'a','周衡受伤。')
        second=self.view()
        update=context_update(first,second)
        self.assertEqual(set(update['actors']),{'2'})
        self.assertEqual(update['actors']['2']['condition'],'受伤')
        self.assertNotIn('hp',update['actors']['2'])
        self.state['actors']['2']['hp']=4
        self.game.engine.event(self.state,'b','周衡又受到了6点伤害。')
        third=self.view()
        update=context_update(second,third)
        self.assertNotIn('actors',update)
        self.assertEqual([r['id'] for r in update['current_command_results']],['b'])
        self.state['actors']['2'].update(major_wound=True,status='unconscious')
        self.state['actors']['1']['can_participate']=False
        update=context_update(third,self.view())
        self.assertEqual(set(update['actors']),{'1','2'})
        self.assertEqual(update['actors']['2']['status'],'unconscious')
        self.assertNotIn('current_command_results',update)

    def test_changed_equipment_and_clearing_ground(self):
        before=self.view()
        self.state['objects']['cloth']={'name':'方巾','holder':None}
        ground=self.view()
        self.assertEqual(context_update(before,ground)['unheld_equipment'],['方巾'])
        self.state['objects']['cloth']['holder']='0'
        delta=context_update(ground,self.view())
        self.assertEqual(delta['unheld_equipment'],[])
        self.assertEqual(set(delta['actors']),{'0'})
        self.assertIn('方巾',delta['actors']['0']['equipment']['held'])

    def test_expiry_removal_reorder_and_explicit_clear(self):
        before=self.view()
        before.update(active_schedules=[{'id':'t','remaining':1},{'id':'b','remaining':3}],exchange={'id':'ex'},
                      resolution={'exchange':True},confirmation={'kind':'exchange_check'})
        after=deepcopy(before)
        after['active_schedules'].reverse()
        self.assertNotIn('active_schedules',context_update(before,after))
        after.update(active_schedules=[{'id':'b','remaining':2},{'id':'c','remaining':1}],
                     exchange=None,confirmation=None,resolution=None,
                     due_reminders=[{'description':'时间到'}])
        result={'status':'continue','current':after}
        wire=render_feedback(result,previous=before)
        update=read_feedback(wire)['update']
        self.assertEqual(update['removed_schedules'],['t'])
        self.assertEqual(update['active_schedules'],after['active_schedules'])
        for k in ('exchange','resolution','confirmation'):self.assertIsNone(update[k])
        history=[{},dict(content=render_context(before)),dict(role='tool',content=wire)]
        self.assertEqual(read_messages(history),after)

    def test_full_start_batch_and_resume_without_duplicate_delivery(self):
        self.model.script.extend([batch(PAUSE,TIMER),ConnectionError('interruption')])
        paused=self.game.submit(self.sid,self.command)
        self.assertTrue(paused['paused'])
        seen=self.model.messages[-1]
        start=read_context(seen[1]['content'])
        self.assertEqual(start['history'][-1]['text'],self.command.message)
        self.assertEqual(start['player_request']['message'],self.command.message)
        self.assertEqual(len(start['actors']),6)
        self.assertNotIn('update',read_feedback(seen[-2]['content']))
        delta=read_feedback(seen[-1]['content'])['update']
        self.assertEqual(set(delta['actors']),{'1'})
        self.assertEqual(len(delta['active_schedules']),1)
        self.assertFalse(set(delta)&{'history','rules','weapon_types','player_request','previous_results'})
        self.open(batch((FLAG,dict(actor_ref='1',can_participate=True,reason='门打开了')),BAD),finish_call())
        cmd=Command(command_id='resume',expected_version=paused['version'],action='continue',
                    work_ref=paused['work_ref'])
        done=self.game.submit(self.sid,cmd)
        self.assertFalse(done['paused'])
        self.assertEqual(seen,self.model.messages[0])
        msgs=self.model.messages[-1]
        change=read_feedback(msgs[-2]['content'])['update']
        self.assertTrue(change['actors']['1']['can_participate'])
        self.assertNotIn('active_schedules',change)
        self.assertEqual(read_feedback(msgs[-1]['content'])['status'],'rejected')
        ids=[e['id'] for e in read_messages(msgs)['current_command_results']]
        self.assertEqual(len(set(ids)),len(ids))
        self.assertEqual(ids,self.game.store.state(self.sid)[1]['events'])
        self.assertEqual(self.game.submit(self.sid,cmd),done)

    def test_due_once_while_messages_continue(self):
        before=self.view()
        self.state['resolution']={'id':'review_1','completed_round':1,'due_reminders':[{'description':'到点'}]}
        first=self.game._present_context(self.state,self.work)
        second=self.game._present_context(self.state,self.work)
        self.assertIn('due_reminders',context_update(before,first))
        self.assertNotIn('due_reminders',context_update(first,second))
