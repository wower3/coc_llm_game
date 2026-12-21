"""Current contract integration: real boardgame.io + durable SQLite + dice."""
from demos.combat.tests.text_input import read_messages
from demos.combat.tests.native_input import fixture_call
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from pydantic import ValidationError
from demos.combat.src.app import Agent,Combat,Command,DemoError,Store,create_app
from demos.combat.src.contracts import Propose,Finish,TOOLS,VERSION,MAX_CALLS
from demos.combat.src import weapons
from src_test.domain.game.director import DirectorReply,DirectorToolCall

class Sequence:
    def __init__(self,*values):
        self.values=iter(values)
        self.calls=0
    def __call__(self,bound):
        value=next(self.values)
        assert 0<=value<bound,(value,bound)
        self.calls+=1
        return value

class NativeModel:
    """A test decision-maker; no rule math or persistence in this double."""
    def __init__(self):
        self.calls=0
        self.fail=False
        self.silent=False
        self.extra_tool=False
        self.seen=[]
    def respond(self,messages,tools):
        self.calls+=1
        self.seen.append([t['function']['name'] for t in tools])
        if self.fail:
            raise RuntimeError('synthetic network failure')
        if self.silent:
            return DirectorReply(content='没有调用工具',input_tokens=1,output_tokens=1)
        context=read_messages(messages)
        d=context['pending_decision']
        actor=d.get('actor_ref')
        action=None
        if d['controller']=='director':
            if d['kind']=='resolution':
                action=None
            elif d['kind']=='response':
                action={'action_type':'dodge'}
            else:
                target=next(k for k,a in context['actors'].items() if a['side']!=context['actors'][actor]['side'] and a.get('can_participate',True))
                action={'action_type':'melee_attack','actor_ref':actor,'target_ref':target,'weapon_name':context['actors'][actor]['equipment']['current']}
        elif not context['player_action_used']:
            choice=context['player_request']['action']
            if choice=='attack':
                action={'action_type':'melee_attack','actor_ref':'0','target_ref':context['player_request']['target_ref'],'weapon_name':context['actors']['0']['equipment']['current']}
            elif choice in ('dodge','fight_back'):
                action={'action_type':choice}
                if choice=='fight_back':
                    action['weapon_name']=context['actors']['0']['equipment']['current']
            elif choice=='pass':
                action={'action_type':'pass','actor_ref':'0'}
        if action:
            name,args=fixture_call(action,context)
        else:
            name,args='finish_combat_reply',{'reply':'请根据当前局面继续选择或确认。'}
        if self.extra_tool:
            name='roll_dice'
        return DirectorReply(tool_calls=(DirectorToolCall(id=f'call_{self.calls}',name=name,arguments=args),),input_tokens=10,output_tokens=10)

class CombatTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'combat.db'
        self.store=Store(self.path)
        self.serial=0
    def tearDown(self):
        self.tmp.cleanup()
    def game(self,*values,opening='defend',scenario='duel',model=None):
        rng=Sequence(*values)
        c=Combat(self.store,agent=Agent(self.store,model=model) if model else None,randbelow=rng)
        sid,_=c.new('model' if model else 'rules',opening,scenario)
        return c,sid,rng
    def send(self,c,sid,action,**kwargs):
        self.serial+=1
        return c.submit(sid,Command(command_id=f'cmd_{self.serial}',expected_version=self.store.state(sid)[0],action=action,**kwargs))
    def confirm(self,c,sid,r):
        return self.send(c,sid,'confirm',confirmation_ref=r['confirmation']['ref'])

    def test_choose_is_not_confirmation_and_dodge_tie(self):
        c,sid,rng=self.game(0,2,0,2)
        r=self.send(c,sid,'dodge')
        self.assertEqual((rng.calls,len(r['rolls'])),(0,0))
        self.assertEqual(r['confirmation']['kind'],'exchange_check')
        r=self.confirm(c,sid,r)
        self.assertEqual(rng.calls,4)
        self.assertEqual(self.store.state(sid)[1]['actors']['0']['hp'],12)
        self.assertEqual(r['allowed'],['attack','pass'])

    def test_attack_damage_needs_second_confirmation(self):
        c,sid,rng=self.game(0,4,0,9,2,opening='attack')
        r=self.send(c,sid,'attack',target_ref='1')
        self.assertEqual(rng.calls,0)
        r=self.confirm(c,sid,r)
        self.assertEqual((rng.calls,r['confirmation']['kind']),(4,'damage'))
        self.assertEqual(self.store.state(sid)[1]['actors']['1']['hp'],11)
        with self.assertRaises(DemoError):
            self.send(c,sid,'modify')
        r=self.confirm(c,sid,r)
        self.assertEqual((rng.calls,self.store.state(sid)[1]['actors']['1']['hp']),(5,8))
        self.assertEqual(r['allowed'],['dodge','fight_back'])

    def test_extreme_attacker_fixed_damage_and_npc_con(self):
        c,sid,rng=self.game(0,1,0,9,0,9,opening='attack')
        r=self.send(c,sid,'attack',target_ref='1')
        r=self.confirm(c,sid,r)
        self.assertTrue(r['ended'])
        self.assertEqual(rng.calls,6)
        self.assertEqual(self.store.state(sid)[1]['actors']['1']['status'],'unconscious')
        self.assertTrue(any(x.get('fixed') for x in r['rolls']))

    def test_fight_back_extreme_still_rolls_ordinary_damage(self):
        c,sid,rng=self.game(0,4,0,1,1)
        r=self.confirm(c,sid,self.send(c,sid,'fight_back'))
        self.assertEqual(r['confirmation']['kind'],'damage')
        self.assertEqual(rng.calls,4)
        r=self.confirm(c,sid,r)
        self.assertEqual(self.store.state(sid)[1]['actors']['1']['hp'],9)
        self.assertEqual(r['allowed'],['attack','pass'])

    def test_major_wound_con_is_independent_and_damage_cannot_cancel(self):
        c,sid,rng=self.game(1,0,0,9,0,9)
        r=self.confirm(c,sid,self.send(c,sid,'dodge'))
        self.assertEqual((r['actors'][0]['hp'],rng.calls),(6,4))
        self.assertEqual(r['confirmation']['kind'],'constitution')
        self.assertFalse(r['confirmation']['modifiable'])
        with self.assertRaises(DemoError):
            self.send(c,sid,'modify')
        r=self.confirm(c,sid,r)
        self.assertEqual(r['actors'][0]['status'],'昏迷')
        self.assertEqual(rng.calls,6)

    def test_modify_response_preserves_enemy_declaration_and_stales_card(self):
        c,sid,rng=self.game()
        r=self.send(c,sid,'dodge')
        old=r['confirmation']['ref']
        r=self.send(c,sid,'modify')
        self.assertEqual(r['allowed'],['dodge','fight_back'])
        self.assertEqual(self.store.state(sid)[1]['exchange']['attacker'],'1')
        with self.assertRaises(DemoError):
            self.send(c,sid,'confirm',confirmation_ref=old)
        self.assertEqual(rng.calls,0)

    def test_modify_own_attack_returns_original_turn(self):
        c,sid,rng=self.game(opening='attack')
        r=self.send(c,sid,'attack',target_ref='1')
        r=self.send(c,sid,'modify')
        self.assertEqual(r['allowed'],['attack','pass'])
        self.assertIsNone(self.store.state(sid)[1]['exchange'])
        self.assertEqual(rng.calls,0)

    def test_old_card_not_valid_after_revised_response(self):
        c,sid,rng=self.game()
        first=self.send(c,sid,'dodge')['confirmation']['ref']
        self.send(c,sid,'modify')
        r=self.send(c,sid,'fight_back')
        self.assertNotEqual(first,r['confirmation']['ref'])
        with self.assertRaises(DemoError):
            self.send(c,sid,'confirm',confirmation_ref=first)
        self.assertEqual(rng.calls,0)

    def test_environment_exact_duplicates_dedup_without_old_snapshot_cache(self):
        c,sid,rng=self.game();_,state=self.store.state(sid)
        circumstance={'reason':'借货箱避开来袭','modifier':{'kind':'bonus_die','count':1},'applies_to':'acting_character_check','scope':'this_check'}
        request=Propose.model_validate({'action':{'action_type':'dodge','respond_to':'a_opening','circumstances':[circumstance,circumstance]}})
        c.engine.propose(sid,state,request.action,'environment_one')
        self.assertEqual(state['steps'][0]['modifiers']['0'],1)
        self.assertNotIn('rulings',state)
        self.assertEqual(c.engine._circumstances(state,'0','1',[],'dodge'),[])
        self.assertEqual(rng.calls,0)

    def test_retired_basis_contract_rejected_but_narrative_reason_is_accepted(self):
        c,sid,rng=self.game();_,state=self.store.state(sid)
        circumstance={'reason':'借周衡的实际掩护','modifier':{'kind':'bonus_die','count':1},'applies_to':'acting_character_check','scope':'this_check'}
        for basis in ('invented','weapon_1'):
            with self.assertRaises(ValidationError):
                Propose.model_validate({'action':{'action_type':'dodge','respond_to':'a_opening','circumstances':[{**circumstance,'basis_refs':[basis]}]}})
        action=Propose.model_validate({'action':{'action_type':'dodge','respond_to':'a_opening','circumstances':[circumstance]}}).action
        c.engine.propose(sid,state,action,'narrative_basis');self.assertEqual(state['steps'][0]['modifiers']['0'],1)
        self.assertEqual(rng.calls,0)

    def test_normal_detail_does_not_equip_or_change_numbers(self):
        c,sid,rng=self.game()
        _,state=self.store.state(sid)
        args=Propose.model_validate({'action':{'action_type':'establish_detail','name':'空木箱','description':'仓库门边的空木箱'}})
        result=c.engine.propose(sid,state,args.action,'new_prop')
        self.assertIsNone(state['objects'][result['object_ref']]['holder'])
        self.assertEqual(state['actors']['0']['weapon_ref'],'weapon_0')
        self.assertEqual(state['actors']['0']['hp'],12)
        self.assertEqual(rng.calls,0)

    def test_real_result_reference_is_valid_but_not_automatically_persistent(self):
        c,sid,rng=self.game()
        _,state=self.store.state(sid)
        c.engine.event(state,'prior_action','此前行动带来本次可利用的机会。')
        request={'reason':'利用本次机会','modifier':{'kind':'bonus_die','count':1},'applies_to':'acting_character_check','scope':'this_check'}
        values=c.engine._circumstances(state,'0','1',[request],'dodge')
        self.assertEqual(len(values),1)
        self.assertEqual(c.engine._circumstances(state,'0','1',[],'dodge'),[])
        self.assertEqual(rng.calls,0)

    def test_team_ally_and_enemy_use_actual_dice_before_next_pc_choice(self):
        c,sid,rng=self.game(0,2,0,2,0,4,0,2,scenario='team',opening='attack')
        r=self.send(c,sid,'pass')
        r=self.confirm(c,sid,self.send(c,sid,'dodge'))
        self.assertEqual(r['allowed'],['dodge','fight_back'])
        self.assertEqual(rng.calls,8)
        self.assertTrue(any(x['actor_ref']=='2' for x in r['rolls']))
        self.assertEqual(self.store.state(sid)[1]['exchange']['attacker'],'3')

    def test_conflict_end_preserves_dying_without_new_medical_turn(self):
        c,sid,rng=self.game(1,0,0,9,0,2)
        _,state=self.store.state(sid)
        state['actors']['0']['hp']=1
        self.store.save(sid,0,state)
        r=self.confirm(c,sid,self.send(c,sid,'dodge'))
        self.assertTrue(r['conflict_ended'])
        self.assertTrue(r['ended'])
        version,state=self.store.state(sid)
        self.assertIn('0',state['medical_due'])
        self.assertEqual(state['actors']['0']['status'],'dying')
        self.assertIn('濒死',r['decision'])
        self.assertIsNone(r['pending_ref'])
        self.assertIsNone(r['confirmation'])
        self.assertEqual(r['allowed'],[])
        with self.assertRaises(ValidationError):
            Propose.model_validate({'action':{'action_type':'advance_medical_round'}})
        self.assertEqual(rng.calls,4)

    def test_ended_with_ongoing_effect_is_read_only(self):
        c,sid,rng=self.game(opening="attack")
        version,state=self.store.state(sid)
        action=Propose.model_validate({"action":{"action_type":"combat_schedule","operation":"add",
            "definition":{"kind":"ongoing_damage","target_ref":"1","description":"现场仍有浓烟",
                "amount":{"fixed":1},"trigger":"round_end","duration":{"kind":"occurrences","count":2}},
            "reason":"浓烟未散"}}).action
        c.engine.propose(sid,state,action,"smoke")
        c.engine.end_combat(state)
        self.store.save(sid,version,state)
        public=c.public(sid)
        self.assertTrue(public["ended"] and public["conflict_ended"])
        self.assertIn("持续危险",public["decision"])
        self.assertEqual(public["effects"][0]["remaining"],2)
        self.assertIsNone(public["pending_ref"])
        self.assertEqual(public["allowed"],[])
        with self.assertRaises(DemoError):
            self.send(c,sid,"wait_round")
        with self.assertRaises(DemoError):
            c.engine.propose(sid,state,action,"after")
        self.assertEqual(c.public(sid),public)
        self.assertEqual(rng.calls,0)

    def test_shortcuts_rejected_before_work_or_receipt_in_both_modes(self):
        for model in (None,NativeModel()):
            c,sid,rng=self.game(opening="attack",scenario="team",model=model)
            v,s=self.store.state(sid)
            s["actors"]["1"]["can_participate"]=False
            self.store.save(sid,v,s)
            before=self.store.state(sid)
            self.assertEqual([t["ref"] for t in c.public(sid)["targets"]],["3"])
            with patch.object(c.store,"begin",wraps=c.store.begin) as begin:
                for action,target,status in (("dodge",None,409),("fight_back",None,409),
                        ("wait_round",None,409),("pass","3",422),("attack",None,422),
                        ("attack","0",422),("attack","1",422),("attack","2",422),("attack","x",422)):
                    with self.assertRaises(DemoError) as error:
                        self.send(c,sid,action,target_ref=target)
                    self.assertEqual(error.exception.status,status)
                begin.assert_not_called()
            self.assertEqual(before,self.store.state(sid))
            self.assertEqual(rng.calls,0)
            if model:
                self.assertEqual(model.calls,0)

    def test_invalid_rules_output_reports_error_without_repeating(self):
        c,sid,rng=self.game(opening="attack")
        with patch.object(c,"_rules_call",return_value=("not_a_tool",{})) as rules:
            result=self.send(c,sid,"pass")
        self.assertTrue(result["paused"])
        self.assertIn("unknown_tool",result["pause_reason"])
        rules.assert_called_once()
        self.assertEqual(rng.calls,0)

    def test_unknown_model_tool_is_rejected_and_bounded(self):
        model=NativeModel();model.extra_tool=True
        c,sid,rng=self.game(model=model)
        r=self.send(c,sid,'dodge')
        self.assertTrue(r['paused'])
        self.assertEqual(model.calls,24)
        self.assertEqual(rng.calls,0)

    def test_duplicate_confirm_receipt_and_new_id_do_not_reroll(self):
        c,sid,rng=self.game(0,2,0,2)
        r=self.send(c,sid,'dodge')
        cmd=Command(command_id='confirmation',expected_version=r['version'],action='confirm',confirmation_ref=r['confirmation']['ref'])
        after=c.submit(sid,cmd)
        self.assertEqual(c.submit(sid,cmd),after)
        self.assertEqual(rng.calls,4)
        with self.assertRaises(DemoError):
            self.send(c,sid,'confirm',confirmation_ref=cmd.confirmation_ref)
        self.assertEqual(rng.calls,4)

    def test_failed_state_commit_restores_dice_on_new_process_object(self):
        c,sid,rng=self.game(0,2,0,2)
        r=self.send(c,sid,'dodge')
        cmd=Command(command_id='dice_failure',expected_version=r['version'],action='confirm',confirmation_ref=r['confirmation']['ref'])
        with self.store.connection() as db:
            db.execute("CREATE TRIGGER fail_save BEFORE UPDATE ON sessions BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            c.submit(sid,cmd)
        self.assertEqual(rng.calls,4)
        self.assertEqual(self.store.state(sid)[0],r['version'])
        with self.store.connection() as db:
            db.execute('DROP TRIGGER fail_save')
        restored=Combat(Store(self.path),randbelow=rng)
        out=restored.submit(sid,cmd)
        self.assertFalse(out['paused'])
        self.assertEqual(rng.calls,4)

    def test_native_only_two_tools_and_no_reviewer(self):
        model=NativeModel()
        c,sid,rng=self.game(model=model)
        r=self.send(c,sid,'dodge')
        self.assertIsNotNone(r['confirmation'])
        self.assertEqual((model.calls,rng.calls),(2,0))
        self.assertTrue(all(x==list(__import__('demos.combat.src.contracts',fromlist=['MODELS']).MODELS) for x in model.seen))

    def test_budget_pause_continue_same_24_and_cumulative_no_60_cap(self):
        model=NativeModel(); model.silent=True
        c,sid,rng=self.game(model=model)
        r=self.send(c,sid,'dodge')
        self.assertTrue(r['paused'])
        self.assertEqual((model.calls,r['model_calls']), (24,24))
        model.silent=False
        cmd=Command(command_id='resume',expected_version=r['version'],action='continue',work_ref=r['work_ref'])
        r=c.submit(sid,cmd)
        self.assertFalse(r['paused'])
        self.assertEqual((model.calls,r['model_calls'],rng.calls),(26,26,0))
        self.assertEqual(c.submit(sid,cmd),r)
        self.assertEqual(self.store.calls(sid),26)
        with self.store.connection() as db:
            for n in range(61):
                db.execute("INSERT INTO model_calls(session,work,segment,status) VALUES(?,?,0,'fixture')",(sid,'history'))
        self.assertGreater(c.public(sid)['model_calls'],60)
        # Historic calls do not prevent a new segment from actually starting.
        self.assertIsInstance(self.store.start_call(sid,{'id':'after_sixty','segment':0}),int)

    def test_provider_failure_after_damage_preserves_and_continue_does_not_reroll(self):
        model=NativeModel()
        c,sid,rng=self.game(0,4,0,9,2,opening='attack',model=model)
        r=self.confirm(c,sid,self.send(c,sid,'attack',target_ref='1'))
        model.fail=True
        r=self.confirm(c,sid,r)
        self.assertTrue(r['paused'])
        self.assertEqual((rng.calls,self.store.state(sid)[1]['actors']['1']['hp']),(5,8))
        model.fail=False
        r=self.send(c,sid,'continue',work_ref=r['work_ref'])
        self.assertEqual(r['allowed'],['dodge','fight_back'])
        self.assertEqual((rng.calls,self.store.state(sid)[1]['actors']['1']['hp']),(5,8))

    def test_team_auto_npc_exchange_and_stops_at_player_response(self):
        # Initial NPC pass -> PC pass -> ally attacks enemy -> NPC dodges,
        # then other NPC declares attack on PC. No PC response chosen for them.
        c,sid,rng=self.game(0,2,0,2,scenario='team',opening='attack')
        r=self.send(c,sid,'pass')
        # Highest enemy (65) follows PC (70), so it stops before ally acts.
        self.assertEqual(r['allowed'],['dodge','fight_back'])
        self.assertEqual(rng.calls,0)
        self.assertEqual(len(r['actors']),4)

    def test_cached_npc_reply_and_dice_survive_failed_commit_and_new_segment(self):
        model=NativeModel()
        c,sid,rng=self.game(0,2,0,2,0,4,0,2,scenario='team',opening='attack',model=model)
        self.send(c,sid,'pass')
        r=self.send(c,sid,'dodge')
        save=self.store.save
        failed=False
        def fail_after_ally_roll(sid,version,state,**kwargs):
            nonlocal failed
            if not failed and any(x['actor_ref']=='2' for x in state['rolls']):
                failed=True
                raise sqlite3.OperationalError('synthetic state commit failure')
            return save(sid,version,state,**kwargs)
        with patch.object(self.store,'save',side_effect=fail_after_ally_roll):
            with self.assertRaises(sqlite3.OperationalError):
                self.confirm(c,sid,r)
        self.assertEqual(rng.calls,8)
        before=self.store.calls(sid)
        restored=Combat(Store(self.path),agent=c.agent,randbelow=rng)
        current=restored.public(sid)
        self.assertTrue(current['paused'])
        out=self.send(restored,sid,'continue',work_ref=current['work_ref'])
        self.assertEqual(rng.calls,8)
        self.assertEqual(out['allowed'],['dodge','fight_back'])
        self.assertEqual(self.store.calls(sid)-before,3)

    def test_actual_transport_limits_and_json_mode(self):
        agent=Agent(self.store)
        self.assertEqual(agent.model.max_output_tokens,32768)
        self.assertEqual(agent.model.timeout_seconds,360)
        payload=agent.model.request_payload([{'role':'user','content':'test'}],TOOLS)
        self.assertNotIn('response_format',payload)
        self.assertNotIn('tool_choice',payload)
        self.assertEqual(len(payload['tools']),11)

    def test_no_enemy_stats_in_public_results_or_state(self):
        c,sid,rng=self.game(0,2,0,2)
        r=self.confirm(c,sid,self.send(c,sid,'dodge'))
        self.assertNotIn('hp',r['actors'][1])
        self.assertNotIn('brawl',r['actors'][1])
        self.assertIsNone(r['rolls'][0]['target'])
        self.assertNotIn('messages',r)
        self.assertNotIn('profile',r)

    def test_schema_forbids_model_numbers_and_extra_tools(self):
        with self.assertRaises(ValidationError):
            Propose.model_validate({'action':{'action_type':'melee_attack','actor_ref':'0','target_ref':'1','weapon_ref':'weapon_0','hp':99}})
        with self.assertRaises(ValidationError):
            Finish.model_validate({'reply':'x','confirmed':True})
        self.assertEqual([t['function']['name'] for t in TOOLS],list(__import__('demos.combat.src.contracts',fromlist=['MODELS']).MODELS))

    def test_api_origin_schema_owner_and_confirmation_routes(self):
        app=create_app(self.path,catalogue=weapons._catalogue(),randbelow=Sequence(0,2,0,2))
        with TestClient(app) as client:
            self.assertEqual(client.get('/api/state').status_code,401)
            self.assertEqual(client.post('/api/new',json={'mode':'rules'}).status_code,200)
            self.assertEqual(client.get('/').status_code,200)
            body={'command_id':'a','expected_version':0,'action':'dodge'}
            self.assertEqual(client.post('/api/action',headers={'Origin':'https://evil.invalid'},json=body).status_code,403)
            self.assertEqual(client.get('/healthz',headers={'Host':'evil.invalid'}).status_code,400)
            self.assertEqual(client.post('/api/action',json={**body,'hp':99}).status_code,422)
            r=client.post('/api/action',json=body).json()
            self.assertEqual(len(r['rolls']),0)
            self.assertEqual(client.post('/api/confirm',json={'command_id':'b','expected_version':r['version'],'action':'confirm'}).status_code,422)
            out=client.post('/api/confirm',json={'command_id':'b','expected_version':r['version'],'action':'confirm','confirmation_ref':r['confirmation']['ref']})
            self.assertEqual(out.status_code,200)
            client.cookies.clear();client.cookies.set(__import__('demos.combat.src.app',fromlist=['COOKIE_NAME']).COOKIE_NAME,'forged')
            self.assertEqual(client.get('/api/state').status_code,401)

if __name__=='__main__':
    unittest.main()
