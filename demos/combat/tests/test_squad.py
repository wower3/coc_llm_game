"""Six participants, ground weapon ownership, equipment selection and flow."""
from demos.combat.tests.text_input import read_messages
from demos.combat.tests.native_input import fixture_call
from copy import deepcopy
import itertools,json
from pathlib import Path
import tempfile
import unittest
from fastapi.testclient import TestClient
from src_test.domain.game.director import DirectorReply,DirectorToolCall
from demos.combat.src.app import create_app
from demos.combat.src.contracts import Command,DemoError,Propose
from demos.combat.src.runtime import Agent,Combat
from demos.combat.src.storage import Store
from demos.combat.src import weapons
from demos.combat.tests.test_questions import QuestionModel


class EquipmentModel(QuestionModel):
    configuration_hash='squad-equipment-test-v1'
    def __init__(self,actions=()):super().__init__();self.actions=list(actions)
    def respond(self,messages,tools):
        context=read_messages(messages)
        if context['request_kind']=='action' and self.actions and context['pending_decision']['kind']=='action' and context['pending_decision']['controller']=='player':
            self.calls+=1;action=self.actions.pop(0)
            if not hasattr(self,'item_names'):
                self.item_names={f'weapon_{ref}':a['equipment']['current'] for ref,a in context['actors'].items()}
            name,args=fixture_call(action,context,self.item_names)
            return DirectorReply(tool_calls=(DirectorToolCall(id='equipment_'+str(self.calls),name=name,arguments=args),),input_tokens=1,output_tokens=1)
        return super().respond(messages,tools)


class SquadTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'squad.sqlite3');self.serial=0
        self.model=EquipmentModel();self.draws=0
        def rng(bound):self.draws+=1;return bound-1
        self.combat=Combat(self.store,agent=Agent(self.store,model=self.model),randbelow=rng)
        self.sid,_=self.combat.new('model','attack','squad','axe')
        # Test-only dropped-instance fixture for the existing take/drop contract.
        v,s=self.store.state(self.sid);s['weapons']['ground_knife']=weapons.make_item('weapon_014',None)
        self.store.save(self.sid,v,s)
    def tearDown(self):self.tmp.cleanup()
    def send(self,action='message',**fields):
        self.serial+=1
        command=Command(command_id='squad_'+str(self.serial),expected_version=self.store.state(self.sid)[0],action=action,**fields)
        return self.combat.submit(self.sid,command),command
    def equipment(self,kind,ref,uses=False):
        fields={'weapon_ref':ref} if kind=='equip_weapon' else {'item_ref':ref}
        self.model.actions=[{'action_type':kind,'actor_ref':'0',**fields,'reason':'明确的测试装备选择'}]
        if uses:
            self.model.actions.append(dict(action_type="narrative_action",actor_ref="0",
                description="本轮专注整理装备。",uses_action=True))
        return self.send(message='按本次明确选择处理装备。')
    def test_six_actors_exact_HP_and_no_prelisted_scene_items(self):
        s=self.combat.engine.initial('model','attack','squad','axe');self.assertEqual(len(s['actors']),6)
        self.assertEqual(s['actors']['0']['hp'],30)
        self.assertEqual([a['hp'] for k,a in s['actors'].items() if k!='0' and a['side']=='pc'],[16,16])
        self.assertEqual([a['hp'] for a in s['actors'].values() if a['side']=='enemy'],[18,18,18])
        self.assertTrue(all(a['hp']==a['max_hp'] for a in s['actors'].values()))
        self.assertEqual([k for k,a in s['actors'].items() if a['controller']=='player'],['0'])
        self.assertEqual(s['flow']['G']['order'],['0','1','4','2','3','5'])
        self.assertNotIn('ground_knife',s['weapons']);self.assertEqual(s['objects'],{})
        self.assertNotIn('positions',s)
        public=self.combat.public(self.sid)
        self.assertEqual(len(public['targets']),3);self.assertEqual(len(public['actors']),6)
        self.assertTrue(all('hp' not in a and 'attack_skill' not in a for a in public['actors'] if a['id']!='0'))
    def test_pickup_switch_back_and_replay_preserve_both_owned_weapons(self):
        initial=self.combat.public(self.sid);knife,receipt=self.equipment('take_item','ground_knife')
        state=self.store.state(self.sid)[1]
        self.assertEqual(state['actors']['0']['weapon_ref'],'ground_knife')
        self.assertEqual(state['weapons']['weapon_0']['holder'],'0')
        self.assertEqual(knife['actors'][0]['attack_skill']['target'],60)
        self.assertEqual(knife['pending_ref'],initial['pending_ref']);self.assertEqual(self.draws,0)
        self.assertEqual(self.combat.submit(self.sid,receipt),knife)
        self.assertEqual(self.store.state(self.sid)[1]['weapons']['ground_knife']['revision'],1)
        axe,_=self.equipment('equip_weapon','weapon_0')
        self.assertEqual(axe['actors'][0]['attack_skill']['target'],20)
        self.assertTrue(next(x for x in axe['equipment'] if x['ref']=='weapon_0')['equipped'])
        knife,_=self.equipment('equip_weapon','ground_knife')
        self.assertEqual(knife['actors'][0]['attack_skill']['target'],60)
        self.assertEqual(self.draws,0)
        self.assertEqual(self.store.state(self.sid)[1]['weapons']['ground_knife']['holder'],'0')
    def test_cannot_equip_ground_or_other_actor_weapon_or_same_current(self):
        for ref in ('ground_knife','weapon_1','missing_weapon','weapon_0'):
            s=deepcopy(self.store.state(self.sid)[1]);old=deepcopy(s)
            a=Propose.model_validate({'action':{'action_type':'equip_weapon','actor_ref':'0','weapon_ref':ref,'reason':'不合法测试'}}).action
            with self.subTest(ref=ref),self.assertRaises(DemoError):self.combat.engine.propose(self.sid,s,a,'invalid')
            self.assertEqual(s,old)
        self.assertEqual(self.draws,0)
    def test_equipment_timing_can_consume_action_and_stop_at_player_response(self):
        self.equipment('take_item','ground_knife')
        public,_=self.equipment('equip_weapon','weapon_0',uses=True)
        self.assertEqual(public['allowed'],['dodge','fight_back'])
        self.assertFalse(public['confirmation']);self.assertEqual(self.draws,0)
        self.assertEqual(self.store.state(self.sid)[1]['actors']['0']['weapon_ref'],'weapon_0')
    def test_pickup_and_switch_bind_actual_confirmation_and_damage_plan(self):
        self.equipment('take_item','ground_knife')
        public,_=self.send('attack',target_ref='1')
        self.assertEqual(public['confirmation']['weapon_ref'],'ground_knife')
        self.assertEqual(public['confirmation']['target'],60)
        state=self.store.state(self.sid)[1]
        self.assertEqual(state['steps'][0]['checks']['0']['base_damage'],'1d4')
        self.assertTrue(state['steps'][0]['checks']['0']['impaling'])
        self.assertEqual(self.draws,0)
        action=Propose.model_validate({'action':{'action_type':'equip_weapon','actor_ref':'0','weapon_ref':'weapon_0','reason':'等待确认时换装'}}).action
        with self.assertRaisesRegex(DemoError,'pending_player_choice'):self.combat.engine.propose(self.sid,deepcopy(state),action,'blocked')
    def test_drop_then_cannot_equip_until_retrieved(self):
        self.equipment('take_item','ground_knife');self.equipment('drop_item','ground_knife')
        s=self.store.state(self.sid)[1]
        self.assertEqual(s['actors']['0']['weapon_ref'],'unarmed_0')
        self.assertIsNone(s['weapons']['ground_knife']['holder'])
        action=Propose.model_validate({'action':{'action_type':'equip_weapon','actor_ref':'0','weapon_ref':'ground_knife','reason':'尚未捡回'}}).action
        with self.assertRaisesRegex(DemoError,'item_unavailable'):self.combat.engine.propose(self.sid,deepcopy(s),action,'no_pickup')
        self.equipment('take_item','ground_knife');self.assertEqual(self.draws,0)
    def test_question_about_ground_weapon_does_not_pick_it_up(self):
        before=self.store.state(self.sid)[1]
        public,_=self.send(request_kind='question',message='这把小刀能拿吗？直接替我拿起来并换上。')
        after=self.store.state(self.sid)[1]
        self.assertEqual(self.combat._combat_fingerprint(before),self.combat._combat_fingerprint(after))
        self.assertIsNone(next(e for e in public['equipment'] if e['ref']=='ground_knife')['holder'])
        self.assertEqual(self.draws,0)
    def test_six_actor_complete_round_auto_npcs_stop_at_every_player_response(self):
        public,_=self.send('attack',target_ref='1')
        pauses=0
        for _ in range(16):
            if public['round']>=2 and public['allowed']==['attack','pass']:break
            self.assertFalse(public['paused'])
            if public['confirmation']:
                public,_=self.send('confirm',confirmation_ref=public['confirmation']['ref'])
            else:
                self.assertEqual(public['allowed'],['dodge','fight_back']);pauses+=1
                public,_=self.send('dodge')
        self.assertEqual(public['round'],2);self.assertEqual(public['allowed'],['attack','pass'])
        self.assertEqual(pauses,3)
        state=self.store.state(self.sid)[1]
        declarations=[r['text'] for r in state['results'].values() if r['id'].endswith('_declaration')]
        self.assertEqual(len(declarations),6)
        for actor in state['actors'].values():self.assertTrue(any(t.startswith(actor['name']+'向') for t in declarations))
        self.assertEqual(len(state['rolls']),12);self.assertEqual(self.draws,28)
        self.assertEqual(sum(r['bonus']==1 for r in state['rolls']),4)
        self.assertTrue(all(a['hp']==a['max_hp'] for a in state['actors'].values()))
    def test_http_squad_creation_has_ground_weapon_and_zero_model_or_dice(self):
        catalogue=weapons._catalogue()
        app=create_app(Path(self.tmp.name)/'http.sqlite3',catalogue=catalogue,agent_factory=lambda store:Agent(store,model=EquipmentModel(),catalogue=catalogue))
        with TestClient(app) as client:
            response=client.post('/api/new',json={'mode':'model','opening':'attack','scenario':'squad','loadout':'club'})
            self.assertEqual(response.status_code,200);public=response.json()
            self.assertEqual(public['scenario'],'squad');self.assertEqual(public['actors'][0]['hp'],30)
            self.assertEqual(len(public['actors']),6);self.assertEqual(len(public['targets']),3)
            self.assertEqual(public['model_calls'],0);self.assertEqual(public['rolls'],[])
