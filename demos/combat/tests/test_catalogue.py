"""Reference-table normalization and latest-character lookup, without models."""
from copy import deepcopy
from decimal import Decimal
import json
import hashlib
from pathlib import Path
import random
import re
import unittest

from demos.combat.catalogue.definitions import build_profiles,digest,validate_profile,JSON_FIELDS,DECIMAL_FIELDS
from demos.combat.catalogue.repository import check_inputs,decode,load_document,install,replace_document,WeaponCatalogue,SCHEMA

BASE=Path(__file__).resolve().parents[1]

class NoDatabase:
    def cursor(self):raise AssertionError('Invalid input must be rejected before database access')

class RecordingDatabase:
    def __init__(self):self.calls=[]
    def cursor(self):return self
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def execute(self,sql,args):self.calls.append((sql,args))
    def fetchall(self):return []

class CatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc=load_document();cls.profiles={r['weapon_id']:r for r in cls.doc['profiles']}

    def test_complete_catalogue_and_schema_columns(self):
        self.assertEqual(set(self.profiles),{'unarmed'}|{'weapon_'+str(n).zfill(3) for n in range(1,105)})
        columns=set(re.findall(r'^    (\w+) (?:VAR|JSON|SMALLINT|DECIMAL|BOOLEAN|CHAR|TIMESTAMP)',SCHEMA.read_text(encoding='utf-8'),re.M))
        self.assertEqual(columns-{'updated_at'},set(self.profiles['weapon_030']))

    def test_all_records_and_export_have_consistent_hashes(self):
        for p in self.profiles.values():validate_profile(p)
        self.assertEqual(self.doc['profiles_sha256'],digest(self.doc['profiles']))

    def test_original_full_rows_retained_without_overwriting(self):
        old=json.loads((BASE/'fixtures/weapons.json').read_text(encoding='utf-8'))
        for raw in old['catalogue']:
            p=self.profiles[raw['id']]
            self.assertEqual({k:p['legacy_source'][k] for k in raw},raw)
            self.assertIn('price_modern',p['legacy_source'])
            self.assertIn('common_era',p['legacy_source'])

    def test_crossbow_interval_is_not_legacy_penetration(self):
        p=self.profiles['weapon_009']
        self.assertEqual(p['legacy_source']['penetration'],1)
        self.assertEqual(p['rounds_per_attack'],2)
        self.assertTrue(p['impaling'])

    def test_handgun_multi_shot_and_capacity_are_separate(self):
        p=self.profiles['weapon_030']
        self.assertEqual((p['attacks_per_round_min'],p['attacks_per_round_max']),(1,3))
        self.assertEqual(p['ammo_capacity_options'],[6])
        self.assertEqual(p['attack_modes'][1]['penalty_dice_each_shot'],1)
        self.assertEqual(p['db_mode'],'none')

    def test_two_shotguns_have_distinct_fire_modes(self):
        double=self.profiles['weapon_059'];semi=self.profiles['weapon_061']
        self.assertEqual(double['attack_modes'][1]['mode'],'two_barrels')
        self.assertEqual(semi['attack_modes'][1]['mode'],'multiple')
        self.assertEqual(double['barrel_count'],2)

    def test_shotgun_ranges_and_slugs_do_not_collapse(self):
        p=self.profiles['weapon_059']
        self.assertIsNone(p['damage_formula'])
        self.assertEqual([r['damage_formula'] for r in p['damage_bands']],['4d6','2d6','1d6'])
        self.assertEqual([r['up_to'] for r in p['damage_bands']],[10,20,50])
        self.assertFalse(p['impaling'])
        slug=p['ammunition_variants'][1]
        self.assertEqual((slug['damage_formula'],slug['range_value'],slug['range_unit'],slug['impaling']),('1d10+6',50,'yard',True))

    def test_auto_fire_does_not_invent_finite_shot_maximum(self):
        p=self.profiles['weapon_085']
        self.assertIsNone(p['attacks_per_round_max'])
        self.assertEqual(p['attack_modes'][0]['mode'],'full_auto')
        self.assertEqual(p['ammo_capacity_options'],[47,97])
        self.assertEqual(p['legacy_source']['ammo_capacity'],'27/97')

    def test_area_radius_is_not_range(self):
        p=self.profiles['weapon_091']
        self.assertEqual(p['damage_formula'],'3d10')
        self.assertEqual(p['area_effect']['radius'],2)
        self.assertEqual(p['range_value'],'20')
        self.assertEqual(p['range_unit'],'yard')

    def test_approved_boomerang_formula_keeps_legacy_text(self):
        p=self.profiles['weapon_027']
        self.assertEqual(p['damage_formula'],'1d8');self.assertEqual(p['db_mode'],'half')
        self.assertEqual(p['range_formula'],'STR/5')
        self.assertIn('halfSTR',p['legacy_source']['damage'])
        stun=self.profiles['weapon_016']
        self.assertIsNone(stun['damage_formula']);self.assertEqual(stun['special_effects'][0]['effect'],'stun')

    def test_adjudicated_values_have_explicit_provenance(self):
        p=self.profiles['weapon_046']
        self.assertEqual(p['uses_per_round_text'],'1')
        self.assertEqual(p['range_unit'],'yard')
        self.assertEqual(p['verification_status'],'adjudicated')
        self.assertEqual(p['field_sources']['name']['source'],'CHG322')
        self.assertTrue(any(i['field']=='identity' for i in p['issues']))

    def test_skill_changes_use_current_character_value(self):
        p=self.profiles['weapon_011'];actor={'revision':0,'skills':{'brawl':80,'axe':20}}
        first=check_inputs(p,actor)
        actor['skills']['axe']=35;actor['revision']=1
        second=check_inputs(p,actor)
        self.assertEqual((first['target'],second['target']),(20,35))
        self.assertEqual((second['hard'],second['extreme']),(17,7))
        self.assertEqual(first['definition_sha256'],second['definition_sha256'])
        self.assertEqual(second['actor_revision'],1)

    def test_pickup_other_definition_changes_skill_source_not_personal_values(self):
        actor={'skills':{'brawl':80,'axe':20,'handgun':45}}
        self.assertEqual(check_inputs(self.profiles['weapon_008'],actor)['target'],80)
        self.assertEqual(check_inputs(self.profiles['weapon_011'],actor)['target'],20)
        self.assertEqual(check_inputs(self.profiles['weapon_030'],actor)['target'],45)

    def test_no_fallback_to_brawl_or_untrained_base(self):
        for key in ('weapon_011','weapon_030'):
            with self.assertRaisesRegex(ValueError,'不回退'):check_inputs(self.profiles[key],{'skills':{'brawl':80}})

    def test_invalid_personal_skill_and_large_skill_not_silently_clamped(self):
        p=self.profiles['weapon_030']
        for value in (True,0,-1,'45',None):
            with self.assertRaises(ValueError):check_inputs(p,{'skills':{'handgun':value}})
        r=check_inputs(p,{'skills':{'handgun':120}})
        self.assertEqual((r['target'],r['hard'],r['extreme']),(120,60,24))
        self.assertEqual(r['purpose'],'reference_only_not_roll_or_possession_permission')

    def test_decimal_json_mysql_roundtrip_preserves_definition_hash(self):
        for key in ('weapon_030','weapon_004','weapon_059','unarmed'):
            p=deepcopy(self.profiles[key]);row=deepcopy(p)
            for f in JSON_FIELDS:row[f]=json.dumps(row[f],ensure_ascii=False)
            for f in DECIMAL_FIELDS:
                if row[f] is not None:row[f]=Decimal(row[f]).quantize(Decimal('.000' if f=='range_value' else '.00'))
            if row['impaling'] is not None:row['impaling']=int(row['impaling'])
            row['updated_at']='ignored timestamp'
            self.assertEqual(decode(row),p)

    def test_explicit_names_survive_official_table_reordering(self):
        legacy=[p['legacy_source'] for p in self.doc['profiles'] if p['legacy_source']]
        official=json.loads((BASE/'catalogue/data/official_weapon_cells.json').read_text(encoding='utf-8'))['rows']
        a=build_profiles(legacy,official)
        random.Random(319).shuffle(official)
        b=build_profiles(legacy,official)
        self.assertEqual(a,b)

    def test_changed_or_missing_official_identity_rejected(self):
        official=json.loads((BASE/'catalogue/data/official_weapon_cells.json').read_text(encoding='utf-8'))['rows']
        first=next(p['legacy_source'] for p in self.doc['profiles'] if p['weapon_id']=='weapon_001')
        with self.assertRaisesRegex(ValueError,'disappeared'):build_profiles([first],[])
        with self.assertRaisesRegex(ValueError,'ambiguous'):build_profiles([first],official+[official[0]])

    def test_tampering_and_duplicate_seed_rejected_before_database_access(self):
        p=deepcopy(self.profiles['weapon_030']);p['damage_formula']='100d100'
        with self.assertRaisesRegex(ValueError,'fingerprint'):validate_profile(p)
        doc={'profiles':[self.profiles['unarmed'],self.profiles['unarmed']]};doc['profiles_sha256']=digest(doc['profiles'])
        with self.assertRaisesRegex(ValueError,'重复'):install(NoDatabase(),doc)

    def test_lookup_parameter_guards_and_wildcards_are_literal(self):
        with self.assertRaises(ValueError):WeaponCatalogue(NoDatabase()).get("x'; DROP TABLE weapons;")
        for value in ('',None):
            with self.assertRaises(ValueError):WeaponCatalogue(NoDatabase()).search(value)
        db=RecordingDatabase();self.assertEqual(WeaponCatalogue(db).search('手枪_%='),[])
        sql,args=db.calls[-1];self.assertIn('%s',sql);self.assertNotIn('手枪',sql);self.assertEqual(args[0],'%手枪=_=%==%')

    def test_assault_rifle_mode_reads_different_current_skills(self):
        p=self.profiles['weapon_066'];actor={'skills':{'rifle_shotgun':70,'submachine_gun':25}}
        self.assertEqual(check_inputs(p,actor,mode='single')['target'],70)
        auto=check_inputs(p,actor,mode='full_auto')
        self.assertEqual((auto['skill_key'],auto['skill_label'],auto['target']),('submachine_gun','射击（冲锋枪）',25))
        actor['skills']['submachine_gun']=45
        self.assertEqual(check_inputs(p,actor,mode='full_auto')['target'],45)
        with self.assertRaises(ValueError):check_inputs(p,actor,mode='not_a_fire_mode')

    def test_book_intervals_and_structured_capacity(self):
        self.assertEqual(self.profiles['weapon_029']['rounds_per_attack'],4)
        self.assertEqual(self.profiles['weapon_091']['rounds_per_attack'],3)
        self.assertEqual(self.profiles['weapon_103']['capacity_profile'],{'kind':'at_least','minimum':10})
        self.assertEqual(self.profiles['weapon_097']['capacity_profile']['kind'],'external_feed')

    def test_burn_and_stun_keep_numerical_damage_separate(self):
        torch=self.profiles['weapon_004'];wire=self.profiles['weapon_015']
        self.assertEqual((torch['damage_formula'],torch['special_effects'][0]['effect']),('1d6','burn'))
        self.assertEqual((wire['damage_formula'],wire['special_effects'][0]['effect']),('2d8','stun'))

    def test_range_band_units_and_rule_tags_follow_resolved_fields(self):
        shotgun=self.profiles['weapon_060']
        self.assertEqual(shotgun['range_unit'],'yard')
        self.assertTrue(all(b['unit']=='yard' for b in shotgun['damage_bands']))
        self.assertNotIn('range_unit',shotgun['unresolved_fields'])
        heavy_sword=self.profiles['weapon_022']
        self.assertFalse(heavy_sword['impaling']);self.assertNotIn('impaling',heavy_sword['rule_tags'])

    def test_official_source_resolves_transcription_disagreements(self):
        for ref,field in (('weapon_018','range_source_conflict'),('weapon_020','impaling'),('weapon_021','range_source_conflict'),('weapon_052','ammo_capacity_options'),('weapon_061','attack_modes'),('weapon_085','ammo_capacity_options')):
            p=self.profiles[ref];self.assertEqual(p['verification_status'],'official_matched');self.assertNotIn(field,p['unresolved_fields'])
            self.assertTrue(any(i.get('resolution')=='official_authoritative' for i in p['issues']))
        self.assertEqual((self.profiles['weapon_018']['range_formula'],self.profiles['weapon_021']['range_formula']),('STR/5','STR/5'))
        self.assertTrue(self.profiles['weapon_020']['impaling'])
        self.assertEqual(self.profiles['weapon_061']['uses_per_round_text'],'1 (2)')

    def test_approved_identity_correction_keeps_original_name(self):
        for ref in ('weapon_019','weapon_046'):
            self.assertEqual(self.profiles[ref]['verification_status'],'adjudicated')
            self.assertNotIn('identity',self.profiles[ref]['unresolved_fields'])
            self.assertNotEqual(self.profiles[ref]['name'],self.profiles[ref]['legacy_source']['name'])
        self.assertEqual(sum(bool(p['unresolved_fields']) for p in self.profiles.values()),0)

    def test_equal_book_text_keeps_official_provenance(self):
        p=self.profiles['weapon_030']
        self.assertEqual(p['field_sources']['uses_per_round_text']['status'],'official')

    def test_revision_update_requires_complete_expected_hashes(self):
        with self.assertRaisesRegex(ValueError,'旧指纹集合'):
            replace_document(NoDatabase(),self.doc,expected_hashes={})

    def test_every_approved_patch_is_applied_and_not_claimed_official(self):
        approved=json.loads((BASE/'catalogue/data/adjudications.json').read_text(encoding='utf-8'))
        review=BASE/'docs/待核武器裁定审阅稿.json'
        self.assertEqual(approved['source_review_sha256'],hashlib.sha256(review.read_bytes()).hexdigest())
        for case in approved['cases']:
            p=self.profiles[case['id']]
            for field,value in case['patch'].items():self.assertEqual(p[field],value)
            self.assertEqual(p['verification_status'],'adjudicated')
            self.assertTrue(any(r.get('id')=='CHG322' and r.get('boundary')==case['boundary'] for r in p['source_refs']))

    def test_conditional_impaling_limits_survive_each_query(self):
        actor={'skills':{'electrical_repair':40,'demolitions':50}}
        for key in ('weapon_093','weapon_094','weapon_095','weapon_101','weapon_102'):
            p=self.profiles[key];self.assertTrue(p['impaling'])
            result=check_inputs(p,actor)
            constraint=result['rule_constraints'][0]
            self.assertTrue(constraint['requires_applicable_initiating_attack_roll'])
            self.assertFalse(constraint['preparation_or_trigger_roll_is_attack'])
            self.assertEqual(constraint['no_attack_roll_damage'],'ordinary_area_damage')
            self.assertTrue(result['mode_conditions']['requires_attack_roll_distinct_from_preparation_or_trigger'])
            self.assertEqual(constraint['execution'],'not_implemented')

    def test_full_regeneration_equals_current_export(self):
        legacy=[p['legacy_source'] for p in self.doc['profiles'] if p['legacy_source']]
        official=json.loads((BASE/'catalogue/data/official_weapon_cells.json').read_text(encoding='utf-8'))['rows']
        self.assertEqual(build_profiles(legacy,official),self.doc['profiles'])

    def test_shuriken_stats_and_rifle_mechanism_follow_approved_identity(self):
        shuriken=self.profiles['weapon_019'];rifle=self.profiles['weapon_046']
        self.assertEqual((shuriken['range_formula'],shuriken['attacks_per_round_max'],shuriken['impaling']),('STR/5',2,True))
        self.assertEqual(rifle['weapon_mechanism'],'bolt_action')
        self.assertNotIn('苦无',shuriken['aliases'])
        self.assertEqual(rifle['skill_key'],'rifle_shotgun')

if __name__=='__main__':unittest.main()
