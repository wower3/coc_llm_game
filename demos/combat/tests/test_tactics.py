"""Free scene actions, narrative facts and real general-check transitions."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from pydantic import ValidationError
from demos.combat.src.contracts import Command, DemoError, Propose, TOOLS
from demos.combat.src.runtime import Agent, Combat
from demos.combat.src.storage import Store
from demos.combat.tests.native_input import call_action
from demos.combat.tests.test_combat_demo import NativeModel, Sequence



def check(**fields):
    return {'action_type':'general_check','actor_ref':'0','statistic':'jump','difficulty':'hard',
            'reason':'翻越受阻货箱需要跳跃。','uses_action':False,
            'success_description':'翻过货箱，落在另一侧。','failure_description':'未能越过，留在原处。', **fields}


class TacticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.store=Store(Path(self.tmp.name)/'tactics.sqlite3')
        self.draws=0
        def miss(bound):self.draws+=1;return bound-1
        self.c=Combat(self.store,agent=Agent(self.store,model=NativeModel()),randbelow=miss)
        self.sid,_=self.c.new('model','attack','squad'); self.s=self.store.state(self.sid)[1]; self.serial=0
    def tearDown(self):self.tmp.cleanup()
    def propose(self,action):
        self.serial+=1
        return self.c.engine.propose(self.sid,self.s,Propose.model_validate({'action':action}).action,'op_'+str(self.serial))
    def narrative(self,**fields):
        return self.propose({'action_type':'narrative_action','actor_ref':'0','description':'退到周衡身后。','uses_action':False,**fields})
    def work(self,kind='action'):
        return self.c._work(self.s,Command(command_id='work',expected_version=0,action='message',request_kind=kind,message='我退到周衡身后，掩护一轮。'))
    def cycle(self):
        start=self.s['flow']['G']['round']
        while self.s['flow']['G']['round']==start:self.c.engine._advance(self.s,self.c.engine.decision(self.s)['actor_ref'])
    def confirm(self):
        self.c.engine.confirm(self.sid,self.s,self.s['steps'][0]['id'])

    def test_contract_has_eleven_tools_and_no_move_or_basis_ids(self):
        raw=json.dumps(TOOLS)
        self.assertEqual(len(TOOLS),11)
        for retired in ('basis_refs','destination_ref','anchor_refs','position_ref'):
            self.assertNotIn(retired,raw)
        with self.assertRaises(ValidationError):Propose.model_validate({'action':{'action_type':'move','actor_ref':'0','destination_ref':'west','reason':'走动'}})
    def test_no_fixed_areas_in_state_or_public_projection(self):
        public=self.c.public(self.sid)
        self.assertNotIn('positions',self.s)
        for a in self.s['actors'].values():self.assertNotIn('position_ref',a)
        self.assertNotIn('position',public['actors'][0])
        self.assertNotIn('position',public['equipment'][0])
    def test_local_reposition_can_be_free_and_updates_no_numeric_stats(self):
        original=deepcopy(self.s);self.narrative()
        for field in ('actors','weapons','flow','rolls'):self.assertEqual(self.s[field],original[field])
        self.assertEqual(self.c.engine.decision(self.s)['actor_ref'],'0')
        self.assertIn('退到周衡',self.s['results'][self.s['events'][-1]]['text'])
    def test_committed_narrative_cost_advances_once(self):
        self.narrative(uses_action=True)
        self.assertEqual(self.c.engine.decision(self.s)['actor_ref'],'1')
        with self.assertRaisesRegex(DemoError,'not_your_action'):self.narrative(uses_action=True)
    def test_actor_turn_and_numeric_state_are_not_free_form(self):
        with self.assertRaisesRegex(DemoError,'not_your_action'):self.narrative(actor_ref='2')
        with self.assertRaises(ValidationError):self.narrative(hp=30)
    def test_ground_pickup_does_not_require_a_position_but_preserves_ownership(self):
        r=self.propose({'action_type':'acquire_item','actor_ref':'0','name':'小刀','weapon_type':'weapon_014','reason':'场上可及的小刀'})
        self.assertEqual(self.s['weapons'][r['item_ref']]['holder'],'0')
        self.assertEqual(self.s['weapons']['weapon_0']['holder'],'0')
        self.assertEqual(self.draws,0)
        self.propose({'action_type':'take_item','actor_ref':'0','item_ref':'weapon_2','reason':'同伴交给我。'})
        self.assertEqual(self.s['weapons']['weapon_2']['holder'],'0')
        self.assertEqual(self.s['actors']['0']['weapon_ref'],r['item_ref'])
    def test_removed_object_cannot_be_taken(self):
        self.s['objects']['crate']={'name':'货箱','holder':None,'revision':0,'removed':True} # test-only unavailable record
        with self.assertRaisesRegex(DemoError,'unknown_reference'):
            self.propose({'action_type':'take_item','actor_ref':'0','item_ref':'crate','reason':'已移走'})
    def test_drop_and_retake_keep_weapon_binding(self):
        for kind in ('drop_item','take_item'):
            self.propose({'action_type':kind,'actor_ref':'0','item_ref':'weapon_0','reason':'本次装备选择'})
        self.assertEqual(self.s['actors']['0']['weapon_ref'],'weapon_0')
        self.assertEqual(self.c.engine._weapon_binding(self.s,'0','weapon_0')['target'],60)
    def test_ordinary_detail_needs_no_anchor_or_position(self):
        r=self.propose({'action_type':'establish_detail','name':'水洼','description':'巷边积水。'})
        self.assertIn(r['object_ref'],self.s['objects']);self.assertEqual(self.draws,0)
    def test_free_action_is_in_public_history_and_read_only_question(self):
        w=self.work();self.s['work']=w
        call_action(self.c,self.sid,self.s,w,{'action_type':'narrative_action',
            'actor_ref':'0','description':'周衡接住威胁，林岚退到身后。','uses_action':False},'context')
        self.assertNotIn('active_situations',self.c.context(self.s,w))
        q=self.work('question');before=self.c._combat_fingerprint(self.s)
        ctx=self.c.context(self.s,q)
        self.assertIn('周衡接住威胁',str(ctx['history']))
        self.assertNotIn('situations',ctx['public_state'])
        self.assertEqual(before,self.c._combat_fingerprint(self.s))
    def test_no_implicit_expiry_or_modifier_from_narrative(self):
        self.narrative()
        before=deepcopy(self.s["results"])
        self.cycle()
        self.assertTrue(all(self.s["results"][ref]==row for ref,row in before.items()))
        self.propose(check())
        self.assertEqual(self.c.engine.confirmation(self.s)["target"],20)

    def test_change_is_a_new_fact_and_keeps_original_event(self):
        self.narrative()
        self.narrative(description="周衡离开，掩护结束。")
        self.assertEqual([self.s["results"][r]["text"] for r in self.s["events"][-2:]],
                         ["退到周衡身后。","周衡离开，掩护结束。"])

    def test_retired_actions_rejected_before_state_changes(self):
        before=deepcopy(self.s)
        with self.assertRaises(ValidationError):self.narrative(situation={})
        with self.assertRaises(ValidationError):self.propose({"action_type":"revise_situation"})
        self.assertEqual(self.s,before)

    def test_retired_check_fields_do_not_create_pending_rolls(self):
        for field in ("success_situation","failure_situation"):
            with self.assertRaises(ValidationError):self.propose(check(**{field:{}}))
        self.assertFalse(self.s["steps"])
        self.assertEqual(self.draws,0)
    def test_response_adjustment_does_not_cancel_existing_attack(self):
        self.s=self.c.engine.initial('model','defend','squad')
        ex=deepcopy(self.s['exchange']);self.narrative()
        self.assertEqual(self.s['exchange'],ex)
        with self.assertRaisesRegex(DemoError,'pending_response'):self.narrative(uses_action=True)
        with self.assertRaisesRegex(DemoError,'not_your_action'):self.propose(check())
    def test_general_check_has_real_base_and_difficulty_before_any_dice_or_outcome(self):
        self.propose(check())
        card=self.c.engine.confirmation(self.s)
        self.assertEqual((card['base_target'],card['target'],card['difficulty']),(40,20,'hard'))
        self.assertTrue(card['modifiable']);self.assertEqual(self.draws,0)
        self.assertNotIn(check()['success_description'],str(self.s['results']))
    def test_general_check_success_saves_only_success_outcome(self):
        self.c.engine.randbelow=Sequence(0,1)
        self.propose(check());self.confirm()
        self.assertIn(check()['success_description'],str(self.s['results']))
        self.assertNotIn(check()['failure_description'],str(self.s['results']))
        self.assertTrue(self.s['rolls'][0]['passed'])
        self.assertEqual(self.c.engine.decision(self.s)['kind'],'resolution')
    def test_regular_success_can_fail_a_hard_requirement(self):
        self.c.engine.randbelow=Sequence(0,3)
        self.propose(check());self.confirm()
        self.assertEqual(self.s['rolls'][0]['level'],'regular');self.assertFalse(self.s['rolls'][0]['passed'])
        self.assertIn(check()['failure_description'],str(self.s['results']))
        self.assertNotIn(check()['success_description'],str(self.s['results']))
    def test_difficulty_matrix_reads_skills_and_attributes(self):
        for key,base in [('jump',40),('dex',70),('str',60)]:
            for difficulty,divisor in [('regular',1),('hard',2),('extreme',5)]:
                with self.subTest(key=key,difficulty=difficulty):
                    self.propose(check(statistic=key,difficulty=difficulty));self.assertEqual(self.c.engine.confirmation(self.s)['target'],base//divisor)
                    self.c.engine.modify(self.sid,self.s)
    def test_general_skill_mutation_is_detected_at_roll_time(self):
        self.propose(check());self.s['actors']['0']['skills']['jump']=80
        with self.assertRaisesRegex(DemoError,'stale_plan'):self.confirm()
        self.assertEqual(self.draws,0)
    def test_unknown_or_forged_statistic_and_self_supplied_target_rejected(self):
        for key in ('missing','hp','max_hp','__dict__'):
            with self.assertRaisesRegex(DemoError,'unsupported_statistic'):self.propose(check(statistic=key))
        with self.assertRaises(ValidationError):self.propose(check(target=99))
    def test_general_check_bonus_penalty_cancel_and_limit(self):
        m=lambda kind,count:{'reason':'实际情境','modifier':{'kind':kind,'count':count}}
        self.propose(check(modifiers=[m('bonus_die',2),m('penalty_die',1)]))
        self.assertEqual(self.c.engine.confirmation(self.s)['bonus'],1);self.c.engine.modify(self.sid,self.s)
        with self.assertRaisesRegex(DemoError,'unsupported_rule'):self.propose(check(modifiers=[m('bonus_die',2),m('bonus_die',1)]))
    def test_general_check_can_be_cancelled_before_roll_but_not_after(self):
        original=deepcopy(self.s['flow']);self.propose(check());self.c.engine.modify(self.sid,self.s)
        self.assertEqual(self.draws,0);self.assertEqual(self.s['flow'],original)
        self.propose(check());self.confirm()
        with self.assertRaisesRegex(DemoError,'already_resolved'):self.c.engine.modify(self.sid,self.s)
    def test_general_check_cost_and_npc_roll_are_real(self):
        self.propose(check(uses_action=True));self.confirm()
        self.assertEqual(self.draws,2);self.assertEqual(self.c.engine.decision(self.s)['kind'],'resolution')
        self.c.engine.finalize_resolution(self.s,True)
        self.assertEqual(self.c.engine.decision(self.s)['actor_ref'],'1')
        self.propose(check(actor_ref='1',statistic='str',uses_action=True))
        self.assertEqual(self.draws,4);self.assertFalse(self.s['steps']);self.assertEqual(self.c.engine.decision(self.s)['kind'],'resolution')
    def test_confirm_replay_after_state_save_failure_reuses_evidence(self):
        self.propose(check());pending=deepcopy(self.s);self.confirm();first=deepcopy(self.s);self.s=pending
        self.confirm();self.assertEqual(self.draws,2);self.assertEqual(self.s,first)
    def test_frozen_general_plan_blocks_equipment_and_new_actions(self):
        self.propose(check())
        for a in ({'action_type':'take_item','actor_ref':'0','item_ref':'ground_knife','reason':'拿刀'},
                  {'action_type':'narrative_action','actor_ref':'0','description':'挪步','uses_action':False}):
            with self.assertRaisesRegex(DemoError,'pending_player_choice'):self.propose(a)
    def test_question_guards_every_new_branch_before_execution(self):
        w=self.work('question')
        actions=[check(),{'action_type':'narrative_action','actor_ref':'0','description':'退后','uses_action':False}]
        for a in actions:
            with self.assertRaisesRegex(DemoError,'read_only_question'):
                call_action(self.c,self.sid,self.s,w,({'action':a})['action'],'readonly')
    def test_consumed_action_cannot_be_used_for_another_player_decision(self):
        w=self.work();self.s['work']=w
        call_action(self.c,self.sid,self.s,w,({'action':check()})['action'],'first')
        with self.assertRaisesRegex(DemoError,'pending_player_choice'):
            call_action(self.c,self.sid,self.s,w,({'action':check()})['action'],'second')
    def test_narrative_projection_does_not_expose_internal_actor_stats(self):
        self.narrative();public=self.c.public(self.sid,1,self.s)
        for actor in public['actors'][1:]:self.assertNotIn('hp',actor);self.assertNotIn('skills',actor)
        self.assertNotIn('situations',public)


if __name__=='__main__':unittest.main()
