from demos.combat.tests.native_input import call_action
"""Actual acquisition without a pre-enumerated scene inventory."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from pydantic import ValidationError
from demos.combat.src.contracts import Command, DemoError, Propose
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.src import weapons
from demos.combat.tests.test_squad import EquipmentModel


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'new.sqlite3'
        self.store=Store(self.path);self.model=EquipmentModel();self.draws=0;self.serial=0
        def rng(bound):self.draws+=1;return bound-1
        self.c=Combat(self.store,agent=Agent(self.store,model=self.model),randbelow=rng)
        self.sid,_=self.c.new('model','attack','squad','axe');self.s=self.store.state(self.sid)[1]
    def tearDown(self):self.tmp.cleanup()
    def action(self,fields,op=None):
        self.serial+=1
        return self.c.engine.propose(self.sid,self.s,Propose.model_validate({'action':fields}).action,op or f'unit_{self.serial}')
    def acquire(self,**fields):
        return self.action({'action_type':'acquire_item','actor_ref':'0','name':'拆箱木条',
            'weapon_type':'weapon_008','reason':'包装杂物中取一根结实短木条，顺手可及。',**fields})
    def item(self,kind,ref,**fields):
        return self.action({'action_type':kind,'actor_ref':'0','item_ref':ref,'reason':'玩家明确的取放。',**fields})
    def work(self,kind='action'):
        return self.c._work(self.s,Command(command_id='work',expected_version=0,action='message',request_kind=kind,message='拿起木条。'))

    def test_initial_state_has_no_scene_inventory_but_keeps_actor_loadouts(self):
        self.assertEqual(self.s['objects'],{})
        self.assertTrue(all(i['holder'] is not None for i in self.s['weapons'].values()))
        self.assertNotIn('ground_knife',self.s['weapons']);self.assertNotIn('可拾取的小刀',self.s['opening'])
        self.assertIn('货箱',self.s['opening']);self.assertEqual(len(self.s['weapons']),12)
    def test_unregistered_weapon_acquired_and_bound_to_real_skill(self):
        self.s['actors']['0']['skills'].update(brawl=80,axe=20)
        ref=self.acquire()['item_ref'];binding=self.c.engine._weapon_binding(self.s,'0',ref)
        self.assertEqual(binding['target'],80);self.assertEqual(binding['weapon_name'],'拆箱木条')
        self.assertEqual(self.s['actors']['0']['weapon_ref'],ref)
        self.assertEqual(self.s['weapons']['weapon_0']['holder'],'0');self.assertEqual(self.draws,0)
    def test_new_axe_uses_axe_not_brawl(self):
        self.s['actors']['0']['skills'].update(brawl=80,axe=20)
        ref=self.acquire(name='小斧',weapon_type='斧头/镰刀')['item_ref']
        self.assertEqual(self.c.engine._weapon_binding(self.s,'0',ref)['target'],20)
    def test_id_name_and_alias_resolve_same_trusted_type(self):
        cat=self.c.catalogue
        for value in ('weapon_014','小型刀具','Knife, Small (switchblade, etc.)'):
            self.assertEqual(cat.resolve_type(value),'weapon_014')
    def test_unknown_type_rejected_before_any_state_change(self):
        before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,'unknown_weapon_type'):self.acquire(weapon_type='无限伤害神刀')
        self.assertEqual(self.s,before)
    def test_unarmed_is_not_a_scene_item(self):
        before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,'徒手'):self.acquire(weapon_type='unarmed')
        self.assertEqual(self.s,before)
    def test_ordinary_prop_has_no_weapon_math_or_dynamic_description(self):
        ref=self.acquire(name='包装布',weapon_type=None)['item_ref']
        self.assertIn(ref,self.s['objects']);self.assertNotIn(ref,self.s['weapons'])
        self.assertNotIn('description',self.s['objects'][ref]);self.assertEqual(self.s['actors']['0']['weapon_ref'],'weapon_0')
    def test_known_unsupported_type_can_be_carried_but_cannot_attack(self):
        ref=self.acquire(name='弓',weapon_type='weapon_001')['item_ref']
        self.assertFalse(weapons.describe(self.s['weapons'][ref])['supported'])
        with self.assertRaisesRegex(DemoError,'unsupported_weapon'):
            self.action({'action_type':'melee_attack','actor_ref':'0','target_ref':'1','weapon_ref':ref,'circumstances':[]})
        self.assertEqual(self.draws,0)
    def test_free_acquisition_preserves_player_opportunity(self):
        before=self.c.engine.decision(self.s);self.acquire()
        self.assertEqual(self.c.engine.decision(self.s),before)
    def test_costly_acquisition_advances_once(self):
        self.acquire()
        self.assertEqual(self.c.engine.decision(self.s)['actor_ref'],'0')
        self.c._tool(self.sid,self.s,self.work(),"complete_action",
                     dict(actor_ref="0",description="跑到远处取得物品。"),"complete")
        self.assertEqual(self.c.engine.decision(self.s)['actor_ref'],'1')
        with self.assertRaisesRegex(DemoError,'not_your_action'):self.acquire()
    def test_drop_and_retake_reuses_same_actual_instance(self):
        ref=self.acquire()['item_ref'];size=len(self.s['weapons'])
        self.item('drop_item',ref);self.assertIsNone(self.s['weapons'][ref]['holder'])
        self.item('take_item',ref);self.assertEqual(self.s['weapons'][ref]['holder'],'0')
        self.assertEqual(len(self.s['weapons']),size)
    def test_repeat_pickup_self_is_a_noop_and_does_not_consume_decision(self):
        ref=self.acquire()['item_ref'];self.s['actors']['0']['weapon_ref']='weapon_0'
        before=deepcopy(self.s);w=self.work()
        r,_=call_action(self.c,self.sid,self.s,w,({'action':{'action_type':'take_item',
            'actor_ref':'0','item_ref':ref,'reason':'误以为尚在地上。'}})['action'],'repeat')
        self.assertEqual(r['status'],'already_owned');self.assertEqual(r['item_name'],'拆箱木条')
        self.assertFalse(w['player_action_used']);self.assertEqual(self.s,before)
        call_action(self.c,self.sid,self.s,w,({'action':{'action_type':'equip_weapon',
            'actor_ref':'0','weapon_ref':ref,'reason':'按玩家本意改用已持有木条。'}})['action'],'equip')
        self.assertEqual(self.s['actors']['0']['weapon_ref'],ref)
    def test_transfer_releases_previous_selection(self):
        self.item('take_item','weapon_2')
        self.assertEqual(self.s['weapons']['weapon_2']['holder'],'0')
        self.assertEqual(self.s['actors']['2']['weapon_ref'],'unarmed_2')
    def test_pending_card_blocks_new_acquisition(self):
        self.action({'action_type':'melee_attack','actor_ref':'0','target_ref':'1','weapon_ref':'weapon_0','circumstances':[]})
        # Program-only defender response creates the player's confirmation.
        self.action({'action_type':'dodge','respond_to':self.s['exchange']['id'],'circumstances':[]})
        before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,'pending_player_choice'):self.acquire()
        self.assertEqual(self.s,before);self.assertEqual(self.draws,0)
    def test_question_cannot_acquire_or_modify_inventory(self):
        w=self.work('question');before=deepcopy(self.s)
        with self.assertRaisesRegex(DemoError,'read_only_question'):
            call_action(self.c,self.sid,self.s,w,({'action':{'action_type':'acquire_item',
                'actor_ref':'0','name':'木条','weapon_type':'weapon_008','reason':'请求'}})['action'],'question')
        self.assertEqual(self.s,before)
    def test_forged_numeric_effect_rejected_by_contract(self):
        with self.assertRaises(ValidationError):self.acquire(target=100,damage='100d100')
    def test_description_never_leaks_from_weapon_instance_to_model_or_ui(self):
        ref=self.acquire(name='小刀',weapon_type='weapon_014')['item_ref']
        self.s['weapons'][ref]['description']='仍在地上，尚无人持有'
        self.s['actors']['0']['weapon_ref']='weapon_0'
        ctx=self.c.context(self.s,self.work());public=self.c.public(self.sid,0,self.s)
        self.assertNotIn('仍在地上',json.dumps(ctx,ensure_ascii=False))
        self.assertNotIn('description',next(i for i in public['equipment'] if i['ref']==ref))
        self.assertIn('小刀',ctx['actors']['0']['equipment']['held'])
    def test_rule_types_are_not_scene_availability(self):
        ctx=self.c.context(self.s,self.work());self.assertGreater(len(ctx['weapon_types']),10)
        self.assertEqual(self.s['objects'],{});self.assertFalse(any(i['holder'] is None for i in self.s['weapons'].values()))
    def test_command_replay_and_restart_preserve_one_acquisition(self):
        self.model.actions=[{'action_type':'acquire_item','actor_ref':'0','name':'拆箱木条',
            'weapon_type':'weapon_008','reason':'顺手拿起场景中包装木条。'}]
        cmd=Command(command_id='durable',expected_version=0,action='message',message='拿起木条。')
        public=self.c.submit(self.sid,cmd);state=self.store.state(self.sid)[1]
        refs=[k for k,i in state['weapons'].items() if i.get('origin')=='acquired'];self.assertEqual(len(refs),1)
        self.assertEqual(self.c.submit(self.sid,cmd),public)
        restart=Combat(Store(self.path),agent=Agent(self.store,model=EquipmentModel()))
        self.assertEqual(sorted(restart.public(self.sid)['equipment'],key=lambda i:i['ref']),sorted(public['equipment'],key=lambda i:i['ref']));self.assertEqual(self.draws,0)


if __name__=='__main__':unittest.main()
