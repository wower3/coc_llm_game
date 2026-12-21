"""CHG388: authoritative round clock, private reminders, cancellation and recovery."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from pydantic import ValidationError
from demos.combat.src.contracts import Command, DemoError, MODELS, Propose, TOOL_SETS
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.src import effects
from demos.combat.src.context_view import model_confirmation
from demos.combat.tests.test_chg384_matrix import ScriptedModel, tool_call, finish_call

TOOL='manage_combat_schedule'

def reminder(text='自动门开锁',after=3,**kwargs):
    return dict(kind='reminder',description=text,after_rounds=after,**kwargs)

def fixed(count=2,**kwargs):
    return dict(kind='ongoing_damage',target_ref='0',description='地面过热',amount={'fixed':1},
                duration={'kind':'occurrences','count':count},**kwargs)

def add(definition):
    return dict(operation='add',definition=definition,reason='场景中已明确约定')

class ScheduleTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'s.sqlite3'
        self.open([])
        self.sid,_=self.game.new('model','attack')
        self.state=self.store.state(self.sid)[1]
        self.i=0

    def open(self,script):
        self.store=Store(self.path)
        self.model=ScriptedModel(script)
        self.game=Combat(self.store,agent=Agent(self.store,model=self.model),randbelow=lambda bound:0)
        self.engine=self.game.engine

    def propose(self,kind,**kwargs):
        self.i+=1
        action=Propose.model_validate({'action':dict(action_type=kind,**kwargs)}).action
        return self.engine.propose(self.sid,self.state,action,str(self.i))

    def schedule(self,definition):
        return self.propose('combat_schedule',**add(definition))['schedule_ref']

    def toggle(self,who,value):
        self.propose('combat_participation',actor_ref=who,can_participate=value,reason='局面变化')

    def test_tool_contract_and_invalid_inputs(self):
        self.assertIn(TOOL,MODELS)
        self.assertNotIn('manage_combat_effect',MODELS)
        self.assertNotIn(TOOL,[t['function']['name'] for t in TOOL_SETS['question']])
        for value in (reminder(after=0),reminder(after=True),reminder(interval_rounds=-1),
                      reminder(amount={'fixed':1}),reminder(duration={'kind':'occurrences','count':0})):
            with self.assertRaises(ValidationError):MODELS[TOOL].model_validate(add(value))
        with self.assertRaises(ValidationError):MODELS[TOOL].model_validate(dict(operation='end',reason='结束'))
        self.assertEqual(MODELS[TOOL].model_validate(add(reminder())).definition.duration.count,1)

    def test_two_effects_three_rounds_and_private_delivery(self):
        self.toggle('1',False)
        self.schedule(fixed())
        self.schedule(reminder('内部约定开门'))
        s=self.state
        hp=s['actors']['0']['hp']
        for boundary in (1,2,3):
            self.propose('pass',actor_ref='0')
            self.assertEqual(s['flow']['G']['round'],boundary+1)
            self.assertEqual(s['actors']['0']['hp'],hp-min(boundary,2))
            self.assertEqual(s['resolution']['completed_round'],boundary)
            self.assertFalse(s['actors']['1']['can_participate'])
            self.assertEqual('due_reminders' in s['resolution'],boundary==3)
            self.assertNotIn('内部约定开门',str(self.game.public(self.sid,0,s)))
            self.assertEqual(effects.at_round_end(s,boundary),([],[]))
            if boundary==3:
                self.assertEqual(s['resolution']['due_reminders'][0]['description'],'内部约定开门')
                self.assertEqual(effects.director_view(s),[])
                self.toggle('1',True)
            self.engine.finalize_resolution(s)
        self.assertIsNone(s['resolution'])
        self.assertEqual(s['flow']['G']['round'],4)
        self.assertTrue(s['actors']['1']['can_participate'])

    def test_interval_update_cancel_and_end(self):
        s=self.state
        recurring=reminder('先约定',after=2,interval_rounds=2,duration={'kind':'occurrences','count':2})
        ref=self.schedule(recurring)
        self.toggle('1',False)
        self.propose('pass',actor_ref='0')
        self.assertIsNone(s['resolution'])
        self.propose('combat_schedule',operation='update',schedule_ref=ref,
                     definition={**recurring,'description':'新约定'},reason='仅修改说明')
        self.assertEqual(s['effects'][ref]['next_boundary'],2)
        for tick in (2,3,4):
            self.propose('pass',actor_ref='0')
            if tick==3:
                self.assertIsNone(s['resolution'])
            else:
                alert=s['resolution']['due_reminders'][0]
                self.assertEqual('id' in alert,tick==2)
                self.assertEqual(alert['description'],'新约定')
                self.assertEqual(alert['remaining'],2-tick//2)
                self.engine.finalize_resolution(s)
        ref=self.schedule(reminder(after=1))
        self.propose('combat_schedule',operation='end',schedule_ref=ref,reason='提前开门')
        self.propose('pass',actor_ref='0')
        self.assertIsNone(s['resolution'])
        self.schedule(reminder())
        self.engine.end_combat(s)
        self.assertEqual(effects.director_view(s),[])
        self.assertEqual(self.engine.decision(s)['kind'],'ended')

    def test_free_suspend_and_restore_does_not_expire_timer(self):
        s=self.state
        ref=self.schedule(reminder(after=1))
        for who,value in [("0",False),("1",False),("1",True),("0",True)]:
            self.toggle(who,value)
        self.assertEqual(s["flow"]["G"]["round"],1)
        self.assertTrue(s["effects"][ref]["active"])
        self.assertIsNone(s["resolution"])
        self.propose("pass",actor_ref="0")
        self.assertTrue(s["effects"][ref]["active"])
        self.propose("pass",actor_ref="1")
        self.assertFalse(s["effects"][ref]["active"])
        self.assertEqual(s["resolution"]["completed_round"],1)

    def test_last_unused_participant_leaving_advances_without_wait(self):
        self.propose("pass", actor_ref="0")
        self.toggle("1", False)
        s = self.state
        self.assertNotIn("wait_round", self.game.public(self.sid, 1, s)["allowed"])
        self.assertEqual(s["flow"]["G"]["round"], 2)
        self.assertEqual(self.engine.decision(s)["actor_ref"], "0")
        with self.assertRaises(DemoError):
            self.engine.wait_round(self.sid, s)

    def test_station_last_actor_leaves_director_sees_new_player_turn(self):
        sid, _ = self.game.new("model", "attack", "squad", "club")
        version, state = self.store.state(sid)
        order = state["flow"]["G"]["order"]
        self.assertEqual((len(order), order[0]), (6, "0"))
        self.model.script.extend(tool_call("complete_action", {"actor_ref": who}, "pass_"+who)
                                 for who in order[:-1])
        self.model.script.extend([
            tool_call("set_combat_participation", dict(actor_ref=order[-1],
                      can_participate=False, reason="最后一人在门内，无法参与。"), "suspend"),
            finish_call("第一轮结束。轮到你行动。")])
        cmd = Command(action="message", message="我在门外扣上搭扣。", expected_version=version,
                      command_id="station")
        result = self.game.submit(sid, cmd)
        self.assertFalse(result["paused"])
        self.assertEqual(result["round"], 2)
        self.assertIn("pass", result["allowed"])
        self.assertEqual(self.model.calls, 7)
        update = self.model.messages[-1][-1]["content"]
        self.assertIn("[round]\n\n2", update)
        self.assertIn('[pending_decision]', update)
        self.assertIn('actor_ref: "0"', update.split("[pending_decision]")[-1])
        self.assertIn('kind: "action"', update.split("[pending_decision]")[-1])
        self.assertEqual(self.game.submit(sid, cmd), result)
        self.assertEqual(self.model.calls, 7)

    def test_participation_boundary_delivers_once_after_forced_roll(self):
        s = self.state
        ref = self.schedule(reminder(after=1))
        self.schedule({**fixed(1), 'amount': {'dice': '1d3'}})
        self.propose("pass", actor_ref="0")
        self.toggle("1", False)
        self.assertEqual(s["flow"]["G"]["round"], 2)
        self.assertEqual(self.engine.decision(s)["kind"], "confirmation")
        with self.assertRaises(DemoError):
            self.toggle("1", True)
        self.engine.confirm(self.sid, s, self.engine.decision(s)["ref"])
        self.assertEqual(len(s["rolls"]), 1)
        self.assertEqual(s["resolution"]["completed_round"], 1)
        self.assertEqual(len(s["resolution"]["due_reminders"]), 1)
        self.toggle("1", True)
        self.engine.finalize_resolution(s)
        self.assertEqual(s["effects"][ref]["triggered"], 1)
        self.assertEqual(s["flow"]["G"]["round"], 2)
        self.assertEqual(self.engine.decision(s)["actor_ref"], "0")
        self.assertIsNone(s["resolution"])

    def test_waiting_and_reentry_do_not_skip_second_boundary(self):
        self.schedule(reminder(after=2))
        with self.assertRaises(DemoError):self.engine.wait_round(self.sid,self.state)
        self.toggle('1',False)
        self.toggle('0',False)
        s=self.state
        self.assertEqual(self.game.public(self.sid,1,s)['allowed'],['wait_round'])
        self.engine.wait_round(self.sid,s)
        self.assertEqual(self.engine.decision(s)['kind'],'waiting')
        self.engine.wait_round(self.sid,s)
        self.assertEqual(s['resolution']['completed_round'],2)
        self.toggle('0',True)
        self.engine.finalize_resolution(s)
        self.assertEqual(s['flow']['G']['round'],3)
        self.assertEqual(self.engine.decision(s)['actor_ref'],'0')

    def test_simultaneous_reminders_defer_until_required_confirmation(self):
        self.toggle('1',False)
        for text in ['开门','钟响']: self.schedule(reminder(text,1))
        self.schedule({**fixed(1),'amount':{'dice':'1d3'}})
        s=self.state
        self.propose('pass',actor_ref='0')
        work=self.game._work(s,Command(action='pass',expected_version=0,command_id='p'))
        self.assertNotIn('due_reminders',self.game.context(s,work))
        card=model_confirmation(s,self.engine,self.game.catalogue,sid=self.sid)
        self.assertEqual(card['available_buttons'],['确认本次掷骰'])
        self.engine.confirm(self.sid,s,card['ref'])
        ctx=self.game.context(s,work)
        self.assertEqual([n['description'] for n in ctx['due_reminders']],['开门','钟响'])
        self.assertEqual(len(s['rolls']),1)
        self.engine.finalize_resolution(s)
        self.assertNotIn('due_reminders',self.game.context(s,work))

    def test_saved_reminder_resume_and_consume_once(self):
        self.open([tool_call(TOOL,add(reminder('自动门解锁',1)),'a'),
                   tool_call('set_combat_participation',dict(actor_ref='1',can_participate=False,reason='隔开'),'b'),
                   tool_call('complete_action',{'actor_ref':'0'},'c'),RuntimeError('interrupted')])
        cmd=Command(action='message',message='关上门',expected_version=0,command_id='start')
        paused=self.game.submit(self.sid,cmd)
        self.assertTrue(paused['paused'])
        st=self.store.state(self.sid)[1]
        self.assertEqual(len(st['resolution']['due_reminders']),1)
        self.assertIn('[due_reminders]',st['work']['messages'][-1]['content'])
        self.open([tool_call('set_combat_participation',dict(actor_ref='1',can_participate=True,reason='已经开门'),'d'),
                   finish_call('到期已处理',call_id='e'),finish_call('门已开',call_id='f')])
        self.assertEqual(self.game.submit(self.sid,cmd),paused)
        self.assertEqual(self.model.calls,0)
        resume=Command(action='continue',command_id='resume',expected_version=paused['version'],work_ref=paused['work_ref'])
        final=self.game.submit(self.sid,resume)
        self.assertFalse(final['paused'])
        self.assertEqual(self.game.submit(self.sid,resume),final)
        self.assertNotIn('[due_reminders]',self.model.messages[1][-1]['content'])
        self.assertNotIn('[due_reminders]',self.model.messages[-1][-1]['content'])
        self.assertEqual(self.model.calls,3)
        st=self.store.state(self.sid)[1]
        self.assertIsNone(st['resolution'])
        self.assertEqual(next(iter(st['effects'].values()))['triggered'],1)
        self.assertEqual(final['round'],2)

    def test_wait_button_question_and_replay_share_clock(self):
        self.schedule(reminder('仅导演收到的开放约定',after=2))
        self.toggle('1',False)
        self.toggle('0',False)
        version=self.store.save(self.sid,0,self.state)
        self.model.script=[finish_call('点击等待一轮。'),finish_call('已到期。',call_id='due'),
                           finish_call('约定已经结束。',call_id='end')]
        ask=Command(action='message',message='如何等待？',request_kind='question',
                    command_id='ask',expected_version=version)
        pub=self.game.submit(self.sid,ask)
        self.assertEqual(pub['round'],1)
        self.assertEqual(pub['allowed'],['wait_round'])
        self.assertNotIn('仅导演收到的开放约定',str(self.model.messages))
        self.assertIn('wait_round',self.model.messages[0][-1]['content'])
        for i in (1,2):
            command=Command(action='wait_round',command_id=f'wait{i}',expected_version=pub['version'])
            pub=self.game.submit(self.sid,command)
            self.assertEqual(pub['round'],i+1)
            self.assertEqual(pub,self.game.submit(self.sid,command))
            self.assertFalse(pub['paused'])
            self.assertEqual(self.model.calls,1 if i==1 else 3)
        self.assertIn('[due_reminders]',self.model.messages[1][-1]['content'])
        self.assertNotIn('wait_round',pub['allowed'])
        self.assertNotIn('仅导演收到的开放约定',str(pub))
