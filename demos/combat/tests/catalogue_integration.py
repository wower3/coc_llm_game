"""Actual read-only MySQL snapshot -> real Node/engine/SQLite capability audit."""
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from demos.combat.src import weapons
from demos.combat.src.contracts import DemoError
from demos.combat.tests.rules_audit import Audit,Session,Draws,check
from src_test.domain.dice.trusted import parse_expression


def run(kind_filter="all"):
    catalogue=weapons.mysql_catalogue()
    check(catalogue.sha256==weapons._catalogue().sha256,'MySQL and current export differ')
    a=Audit(catalogue=catalogue)
    a.report['source']='actual_readonly_mysql105_synthetic_actors_real_node_and_sqlite_controlled_dice'
    a.report['scope']='Normal, critical initiating attack, critical fight-back for all15 current profiles;90 unavailable capability rejections.'
    supported=[];unsupported=[]
    for row in catalogue.records():
        try:weapons.profile(row['weapon_id'],catalogue)
        except DemoError:unsupported.append(row)
        else:supported.append(row)
    check(len(supported)==15 and len(unsupported)==90,'Unexpected capability scope')
    skills={'brawl':80,'axe':31,'sword':47,'spear':59,'flail':71,'dodge':60,'first_aid':40}

    def exercise(row,kind):
        target=skills[row['skill_key']]
        attack_value=target*3//4 if kind=='normal' else 1
        prefix=[attack_value%10,attack_value//10,0,9] if kind!='counter' else [0,9,1,0]
        t=Session(a,opening='attack',draws=Draws(*prefix))
        pc,npc=t.s['actors']['0'],t.s['actors']['1']
        pc.update(str=50,siz=50,hp=100,max_hp=100,skills=deepcopy(skills))
        npc.update(str=50,siz=50,hp=100,max_hp=100,skills={**skills,'dodge':80},dex=90 if kind=='counter' else 60)
        t.s['weapons']['weapon_0']=weapons.make_item(row['weapon_id'],'0',catalogue=catalogue)
        if kind=='counter':
            t.s['exchange']=None;t.s['steps']=[];t.s['flow']=t.c.flow.initial(t.s['actors'])
            t.c.engine._declare(t.s,'1','0','weapon_1',[],'source_counter_'+row['weapon_id'])
            t.begin();t.action('fight_back',weapon_ref='weapon_0')
        else:t.exchange()
        loops=0
        while t.s['steps']:
            loops+=1;check(loops<=3,'Unexpected continuation')
            t.confirm()
        damage=[r for r in t.s['rolls'] if r['actor_ref']=='0' and r['level']=='damage']
        check(len(damage)==1,'Expected one PC damage result')
        base=parse_expression(row['damage_formula'])
        expected=base.minimum if kind in ('normal','counter') else base.maximum+(base.minimum if row['impaling'] else 0)
        check(damage[0]['value']==expected,{'damage':damage,'expected':expected})
        check(bool(damage[0]['impale'])==(kind=='critical' and row['impaling']),'Wrong impaling boundary')
        pc_roll=next(r for r in t.s['rolls'] if r['actor_ref']=='0' and r['label']!='伤害')
        check(pc_roll['target']==target and pc_roll['skill_key']==row['skill_key'],'Wrong personal skill')
        check(t.s['catalogue']['source']=='mysql_combat_weapon_profiles','Not using MySQL source')
        check(t.s['actors']['1']['hp']==100-expected,'Damage not applied once')
        return {'weapon_id':row['weapon_id'],'name':row['name'],'kind':kind,'target':target,'damage':damage[0]['value'],
                'impaling':row['impaling'],'definition_sha256':row['record_sha256'],'source_sha256':catalogue.sha256,'dice_draws':t.rng.calls}

    for row in supported:
        for kind in (('normal','critical','counter') if kind_filter=='all' else (kind_filter,)):
            a.case('SQL-'+row['weapon_id']+'-'+kind,'当前资料驱动实际交锋',lambda row=row,kind=kind:exercise(row,kind),source='weapons')
    for row in (unsupported if kind_filter=='all' else []):
        def reject(row=row):
            try:weapons.profile(row['weapon_id'],catalogue)
            except DemoError as error:
                check('unsupported_weapon' in error.message,'Wrong error')
                return {'weapon_id':row['weapon_id'],'category':row['category'],'rejected_before_dice':True}
            raise AssertionError('Unsupported weapon executed')
        a.case('SQL-reject-'+row['weapon_id'],'未实现武器不因已收录而执行',reject,source='weapons')
    a.report['passed']=all(r['status']=='pass' for r in a.report['rows'])
    a.report['runtime_unchanged']=a.before==a.hashes()
    a.report['checks']={'supported_melee_plus_unarmed':len(supported),'actual_exchanges':45 if kind_filter=='all' else 15,'rejected_profiles':len(unsupported) if kind_filter=='all' else 0,'mysql_matches_export':True}
    a.save()
    print(json.dumps({'passed':a.report['passed'],'checks':a.report['checks'],'result_file':str(a.target)},ensure_ascii=False),flush=True)
    return a.report['passed']


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--kind',choices=['all','normal','critical','counter'],default='all');args=parser.parse_args()
    raise SystemExit(0 if run(args.kind) else 1)
