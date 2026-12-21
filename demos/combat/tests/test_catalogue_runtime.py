"""Runtime source, pinned identity, and every current weapon capability."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from demos.combat.catalogue.definitions import digest
from demos.combat.catalogue.repository import load_document
from demos.combat.src import weapons
from demos.combat.src.app import create_app
from demos.combat.src.contracts import Command,DemoError
from demos.combat.src.runtime import Agent,Combat
from demos.combat.src.storage import Store
from demos.combat.tests.test_combat_demo import Sequence


class RuntimeCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.temp.name)/'test.sqlite3')
        self.catalogue=weapons._catalogue()

    def tearDown(self):self.temp.cleanup()

    def changed(self):
        records=self.catalogue.records()
        for p in records:
            if p['weapon_id']=='weapon_008':
                p['damage_formula']='1d6+1';p.pop('record_sha256');p['record_sha256']=digest(p)
        return weapons.Catalogue(records,source='explicit_changed_test_snapshot')

    def test_all105_profiles_keep_existing15_capabilities(self):
        supported=[];rejected=[]
        for row in self.catalogue.records():
            try:p=weapons.profile(row['weapon_id'],self.catalogue)
            except DemoError:rejected.append(row['weapon_id']);continue
            supported.append(row['weapon_id'])
            self.assertEqual((p['name'],p['base_damage'],p['impaling']),
                             (row['name'],row['damage_formula'],row['impaling']))
            self.assertEqual(p['definition_sha256'],row['record_sha256'])
        self.assertEqual(set(supported),{'unarmed',*('weapon_'+str(n).zfill(3) for n in (2,6,7,8,11,12,13,14,17,20,22,23,24,28))})
        self.assertEqual(len(rejected),90)

    def test_records_return_copies_and_source_is_explicit(self):
        p=self.catalogue.record('weapon_008');p['damage_formula']='90d90'
        self.assertEqual(weapons.profile('weapon_008',self.catalogue)['base_damage'],'1d6')
        self.assertEqual(self.catalogue.source,'validated_export_for_tests')

    def test_database_order_does_not_change_identity(self):
        other=weapons.Catalogue(list(reversed(self.catalogue.records())),source='mysql_test_order')
        self.assertEqual(other.sha256,self.catalogue.sha256)

    def test_mixed_revision_rejected(self):
        records=self.catalogue.records();records[0]['definition_revision']='other'
        records[0].pop('record_sha256');records[0]['record_sha256']=digest(records[0])
        with self.assertRaisesRegex(DemoError,'混用'):weapons.Catalogue(records,source='invalid')

    def test_tampered_record_rejected(self):
        records=self.catalogue.records();records[0]['damage_formula']='100d100'
        with self.assertRaises(ValueError):weapons.Catalogue(records,source='invalid')

    def test_changed_definition_changes_agent_profile(self):
        self.assertNotEqual(Agent(self.store,catalogue=self.catalogue).profile,
                            Agent(self.store,catalogue=self.changed()).profile)

    def test_restart_same_source_resumes_saved_confirmation(self):
        c=Combat(self.store,catalogue=self.catalogue,randbelow=Sequence(0,5,0,9))
        sid,_=c.new('rules','attack');r=c.submit(sid,Command(command_id='attack',expected_version=0,action='attack',target_ref='1'))
        restored=Combat(Store(self.store.path),catalogue=self.catalogue,randbelow=Sequence(0,5,0,9))
        result=restored.submit(sid,Command(command_id='confirm',expected_version=r['version'],action='confirm',confirmation_ref=r['confirmation']['ref']))
        self.assertEqual(result['rolls'][0]['target'],60)

    def test_restart_changed_definition_refuses_no_dice_or_state_loss(self):
        rng=Sequence(0,5,0,9);c=Combat(self.store,catalogue=self.catalogue,randbelow=rng)
        sid,_=c.new('rules','attack');r=c.submit(sid,Command(command_id='attack',expected_version=0,action='attack',target_ref='1'))
        before=self.store.state(sid)
        restored=Combat(self.store,catalogue=self.changed(),randbelow=rng)
        with self.assertRaises(DemoError):restored.submit(sid,Command(command_id='confirm',expected_version=r['version'],action='confirm',confirmation_ref=r['confirmation']['ref']))
        self.assertEqual(self.store.state(sid),before);self.assertEqual(rng.calls,0)
        with self.assertRaises(DemoError):restored.public(sid)

    def test_changed_binding_rejected_at_roll_boundary(self):
        rng=Sequence(0,5,0,9);c=Combat(self.store,catalogue=self.catalogue,randbelow=rng)
        sid,_=c.new('rules','attack');r=c.submit(sid,Command(command_id='attack',expected_version=0,action='attack',target_ref='1'))
        c.engine.catalogue=self.changed()
        with self.assertRaisesRegex(DemoError,'stale_plan'):c.submit(sid,Command(command_id='confirm',expected_version=r['version'],action='confirm',confirmation_ref=r['confirmation']['ref']))
        self.assertEqual(rng.calls,0)

    def test_only_equipped_items_in_director_context(self):
        c=Combat(self.store,catalogue=self.catalogue);sid,_=c.new('rules','attack')
        _,state=self.store.state(sid)
        w=c._work(state,Command(command_id='inventory',expected_version=0,action='message',message='查看当前装备'))
        context=c.context(state,w)
        self.assertEqual(len(context['actors']),2)
        self.assertTrue(all(a['equipment']['current']=='小型棍状物' for a in context['actors'].values()))
        self.assertNotIn('weapon_catalogue',context)
        self.assertEqual(state['catalogue']['sha256'],self.catalogue.sha256)
        self.assertNotIn('weapon_030',json.dumps(context,ensure_ascii=False))

    def test_live_application_mysql_failure_has_no_fallback(self):
        with patch('demos.combat.src.weapons.mysql_catalogue',side_effect=DemoError('unavailable',503)):
            with self.assertRaises(DemoError):create_app(self.store.path)

    def test_heavy_sword_uses_current_nonimpaling_value(self):
        actor={'str':70,'siz':60,'revision':0,'skills':{'sword':47}}
        item=weapons.make_item('weapon_022','0',catalogue=self.catalogue)
        b=weapons.bind(actor,'heavy_sword',item,self.catalogue)
        plan=weapons.damage_plan(b,True)
        self.assertFalse(b['impaling']);self.assertTrue(plan['fixed'])
        self.assertEqual(plan['expression'],'13')

    def test_unimplemented_explosive_keeps_constraints_but_cannot_attack(self):
        d=weapons.describe(weapons.make_item('weapon_094','0'),self.catalogue)
        self.assertFalse(d['supported']);self.assertEqual(len(d['rule_constraints']),1)
        with self.assertRaisesRegex(DemoError,'unsupported_weapon'):weapons.bind({'skills':{'brawl':80,'demolitions':90}},'bomb',weapons.make_item('weapon_094','0'),self.catalogue)


if __name__=='__main__':unittest.main()
