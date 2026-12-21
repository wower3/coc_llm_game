"""Normalize existing data with explicit official corrections and provenance.

Never use the legacy `penetration` integer for impaling or rate of fire.
Source completeness is independent from the current combat executor's scope.
"""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re

BASE = Path(__file__).resolve().parents[1]
REVISION = 'coc7-reference-20261206-r2'
WEAPONS_URL = 'https://cthulhuwiki.chaosium.com/equipment/weapons.html'
COMBAT_URL = 'https://cthulhuwiki.chaosium.com/rules/combat.html'
SKILLS_URL = 'https://cthulhuwiki.chaosium.com/investigators/step-three-occupation-and-skills.html'
SECONDARY_URL = 'https://cthulhuwiki.chaosium.com/investigators/step-two-secondary-attributes.html'
LABELS = {'brawl':'格斗（斗殴）','axe':'格斗（斧）','sword':'格斗（剑）','spear':'格斗（矛）',
          'whip':'格斗（鞭）','flail':'格斗（链枷）','chainsaw':'格斗（链锯）','garrote':'格斗（绞具）',
          'bow':'射击（弓）','handgun':'射击（手枪）','rifle_shotgun':'射击（步枪/霰弹枪）',
          'submachine_gun':'射击（冲锋枪）','machine_gun':'射击（机枪）','heavy_weapons':'射击（重武器）',
          'flamethrower':'射击（火焰喷射器）','throw':'投掷','demolitions':'爆破','artillery':'炮术','electrical_repair':'电器维修'}
SKILL_ALIASES = {'格斗斗殴':'brawl','格斗斧':'axe','格斗剑':'sword','格斗矛':'spear','格斗鞭':'whip',
 '格斗链枷':'flail','格斗链锯':'chainsaw','格斗绞具':'garrote','射击弓':'bow','火器弓':'bow',
 '射击手枪':'handgun','射击步枪':'rifle_shotgun','射击霰弹枪':'rifle_shotgun','射击冲锋枪':'submachine_gun',
 '射击机枪':'machine_gun','射击重武器':'heavy_weapons','射击火焰喷射器':'flamethrower',
 '投掷':'throw','爆破':'demolitions','炮术':'artillery','电器维修':'electrical_repair'}
# Exact public-table row matches only. Similar weapons are not silently merged.
OFFICIAL_MATCHES = json.loads((Path(__file__).with_name('data')/'official_matches.json').read_text(encoding='utf-8'))['matches']
JSON_FIELDS = ('aliases','damage_bands','attack_modes','fumble_profile','capacity_profile','ammo_capacity_options','ammo_consumption','reload_profile',
 'malfunction_profile','area_effect','special_effects','ammunition_variants','common_eras','rule_tags',
 'unresolved_fields','field_sources','issues','source_refs','legacy_source')
DECIMAL_FIELDS = ('range_value','cost_1920s','cost_modern')

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),default=str).encode()).hexdigest()

def decimal_text(value):
    return None if value is None else format(Decimal(str(value)).normalize(),'f')

def skill_key(label):
    cleaned=re.sub(r'[（）()\s]','',label)
    if cleaned not in SKILL_ALIASES:
        raise ValueError('Unknown skill label; cannot guess a specialization: '+label)
    return SKILL_ALIASES[cleaned]

def _category(number,key):
    if number==0:return 'unarmed'
    if number in (1,9):return 'bow'
    if number in (18,19,21,27):return 'thrown'
    if 29<=number<=44:return 'handgun'
    if 45<=number<=56:return 'rifle'
    if 57<=number<=65:return 'shotgun'
    if 66<=number<=74:return 'assault_rifle'
    if 75<=number<=80:return 'submachine_gun'
    if 81<=number<=88:return 'machine_gun'
    if number in (89,92,93,94,95,96,101,102):return 'explosive'
    if number in (97,98,99,100):return 'artillery'
    if number==103:return 'flamethrower'
    if number in (90,91,104):return 'special_projectile'
    if number in (15,16,25,26):return 'special_effect'
    return 'melee'

def _damage(text):
    text=text.lower().replace(' ','').replace('一半db','halfdb')
    mode='half' if 'halfdb' in text else 'full' if 'db' in text else 'none'
    text=text.replace('+halfdb','').replace('+db','')
    effects=[]
    for token,key in (('燃烧','burn'),('burn','burn'),('眩晕','stun'),('stun','stun')):
        if token in text:
            if key not in effects:effects.append(key)
            text=text.replace('+'+token,'').replace(token,'')
    if 'halfstr' in text:return None,'unresolved',effects
    if re.fullmatch(r'\d*d\d+(?:\+\d*d?\d+)*|\d+',text):return text,mode,effects
    # Slash may mean distance bands or area radius; never flatten to one die.
    return None,mode,effects

def _range(text):
    text=text.strip()
    if text.lower()=='touch' or text=='接触':return 'touch',None,None,None
    if text=='布置' or text.lower()=='in place':return 'placed',None,None,None
    if text.upper()=='N/A':return 'not_applicable',None,None,None
    if '/' in text and re.search(r'\d/\d',text) and 'STR' not in text.upper():return 'bands',None,('yard' if 'yard' in text or '码' in text else None),None
    if 'STR' in text.upper():
        formula=re.sub(r'\s|yards?|feet|码|步','',text,flags=re.I)
        unit='yard' if 'yard' in text or '码' in text else 'foot' if 'feet' in text else None
        return 'formula',None,unit,formula
    match=re.fullmatch(r'(\d+(?:\.\d+)?)\s*(yards?|feet|码|步)?',text)
    if match:
        unit=match[2];return 'fixed',str(Decimal(match[1])),('yard' if unit in ('yard','yards','码') else 'foot' if unit=='feet' else None),None
    return 'unresolved',None,None,None

def _capacity(text):
    if text in ('-','=',''):return []
    if re.fullmatch(r'\d+(?:/\d+)*',text):return [int(x) for x in text.split('/')]
    if text in ('One Use','One use','1 only','一次性'):return [1]
    match=re.fullmatch(r'(\d+)次',text)
    return [int(match[1])] if match else []

def _uses(text):
    result={'uses_per_round_text':text,'attacks_per_round_min':None,'attacks_per_round_max':None,
            'rounds_per_attack':None,'attack_modes':[]}
    if not text:return result
    text=' '.join(text.split()).lower()
    if re.fullmatch(r'1/[234]',text):
        result.update(attacks_per_round_min=1,attacks_per_round_max=1,rounds_per_attack=int(text[-1]),
                      attack_modes=[{'mode':'single','rounds_per_attack':int(text[-1])}]);return result
    if text.isdigit():
        result.update(attacks_per_round_min=int(text),attacks_per_round_max=int(text),rounds_per_attack=1,
                      attack_modes=[{'mode':'standard','maximum':int(text)}]);return result
    if text=='1 or 2':
        result.update(attacks_per_round_min=1,attacks_per_round_max=2,rounds_per_attack=1,
                      attack_modes=[{'mode':'one_barrel','attacks':1},{'mode':'two_barrels','attacks':2,'condition':'see_weapon_specific_rules'}]);return result
    if text.startswith('1 ('):
        maximum=int(re.search(r'\((\d+)\)',text)[1]);result.update(attacks_per_round_min=1,attacks_per_round_max=maximum,rounds_per_attack=1,
            attack_modes=[{'mode':'single','attacks':1},{'mode':'multiple','maximum':maximum,'penalty_dice_each_shot':1}])
    elif text.startswith('1 or full auto'):
        result.update(attacks_per_round_min=1,rounds_per_attack=1,attack_modes=[{'mode':'single','attacks':1}])
    if 'full auto' in text:result['attack_modes'].append({'mode':'full_auto','requires':'automatic_fire_rules','maximum':None})
    if 'burst' in text:result['attack_modes'].append({'mode':'burst','burst_size':3,'requires':'automatic_fire_rules'})
    if text.startswith('1 or burst'):
        result.update(attacks_per_round_min=1,rounds_per_attack=1)
        result['attack_modes'].insert(0,{'mode':'single','attacks':1})
    if text in ('one use','in place','n/a'):
        result['attack_modes']=[{'mode':'one_use' if text=='one use' else 'placed','requires':'specific_device_procedure'}]
    return result

def _capacity_profile(text):
    if text in ('-','='):return {'kind':'not_applicable'}
    if text in ('One Use','One use','1 only','一次性'):return {'kind':'one_use','capacity':1}
    options=_capacity(text)
    if options:return {'kind':'fixed' if len(options)==1 else 'options','values':options}
    if text in ('不定','Varies'):return {'kind':'variable'}
    if text in ('Separate','独立'):return {'kind':'external_feed'}
    if text in ('Automagazine','Auto-magazine','自动'):return {'kind':'auto_magazine','capacity':None}
    if text in ('至少10','At least 10'):return {'kind':'at_least','minimum':10}
    return {'kind':'unresolved','raw':text}

def build_profiles(legacy_rows,official_rows):
    prior=json.loads((BASE/'catalogue/data/legacy_reviewed_bindings.json').read_text(encoding='utf-8'))['bindings']
    by_name={row[0]:row for row in official_rows}
    if len(by_name)!=len(official_rows):raise ValueError('Official weapon names are ambiguous')
    result=[]
    for raw in legacy_rows:
        raw=deepcopy(raw);ref=raw['id'];number=int(ref.split('_')[-1]);key=skill_key(raw['skill_used'])
        p={'weapon_id':ref,'name':raw['name'],'aliases':[],'ruleset':'coc7','definition_revision':REVISION,
           'category':_category(number,key),'skill_key':key,'skill_label':LABELS[key],'base_skill_percent':None,
           'impaling':None,'damage_bands':[],'ammo_kind':None,'ammo_consumption':{},'barrel_count':None,
           'weapon_mechanism':None,'fumble_profile':{},'capacity_profile':{},
           'reload_profile':{'status':'not_verified'},'malfunction_profile':{},'area_effect':{},
           'ammunition_variants':[],'cost_1920s':decimal_text(raw['price_1920s']),
           'cost_modern':decimal_text(raw['price_modern']),'cost_currency':'USD',
           'common_eras':[x.strip() for x in re.split(r'[,，]',raw['common_era']) if x.strip()],
           'rule_tags':[],'verification_status':'partial','unresolved_fields':[],
           'field_sources':{},'issues':[],'source_refs':[{'id':'legacy_weapons','kind':'existing_project_database'}],
           'legacy_source':raw}
        damage_text=raw['damage'];range_text=raw['use_range'];capacity_text=raw['ammo_capacity'];mal=raw['malfunction_rating']
        official=None
        if str(number) in OFFICIAL_MATCHES:
            name=OFFICIAL_MATCHES[str(number)]
            if name not in by_name:raise ValueError('Official row disappeared; review source instead of shifting indexes: '+name)
            official=by_name[name]
            assert len(official)==8
            p['aliases'].append(re.sub(r'\*|\(i\)','',official[0]).strip())
            damage_text,range_text,capacity_text=official[2],official[3],official[5]
            p.update(_uses(official[4]));p['verification_status']='official_matched'
            p['source_refs'].append({'id':'official_weapon_table','url':WEAPONS_URL,'row':official[0]})
            for field in ('damage_formula','db_mode','range_kind','range_value','range_unit','range_formula','damage_bands',
                          'uses_per_round_text','attacks_per_round_min','attacks_per_round_max','rounds_per_attack','attack_modes',
                          'ammo_capacity_options','ammo_capacity_text','malfunction_threshold'):
                p['field_sources'][field]={'status':'official','source':'official_weapon_table'}
            mal=int(official[7]) if official[7].isdigit() else None
            if official[7]=='-':p['field_sources']['malfunction_threshold']={'status':'not_applicable','source':'official_weapon_table'}
            elif not official[7]:p['field_sources']['malfunction_threshold']={'status':'unknown','source':'official_weapon_table','note':'empty_source_cell'}
            if str(raw['ammo_capacity'])!=capacity_text and _capacity(str(raw['ammo_capacity']))!=_capacity(capacity_text):
                p['issues'].append({'field':'ammo_capacity_options','legacy':raw['ammo_capacity'],'official':capacity_text,'resolution':'use_official_keep_legacy'})
            for field,old,new in [('damage',raw['damage'],damage_text),('use_range',raw['use_range'],range_text)]:
                if old.lower().replace(' ','').replace('一半','half')!=new.lower().replace(' ',''):
                    p['issues'].append({'field':field,'legacy':old,'official':new,'resolution':'official_normalized'})
        else:p.update(_uses(None))
        p['damage_formula'],p['db_mode'],effects=_damage(damage_text)
        p['special_effects']=[{'effect':x,'source':WEAPONS_URL+'#key','execution':'not_implemented'} for x in effects]
        p['range_kind'],p['range_value'],p['range_unit'],p['range_formula']=_range(range_text)
        p['ammo_capacity_options']=_capacity(capacity_text);p['ammo_capacity_text']=capacity_text
        p['capacity_profile']=_capacity_profile(capacity_text)
        p['malfunction_threshold']=mal if type(mal) is int and 1<=mal<=100 else None
        if p['malfunction_threshold'] is not None:
            p['malfunction_profile']={'comparison':'roll_gte_threshold','threshold':p['malfunction_threshold'],
                                      'source':WEAPONS_URL+'#key','clearing_rules':'not_verified'}
        if ref in prior:
            for field,old_key in (('damage_formula','base_damage'),('db_mode','db_mode'),('impaling','impaling')):
                p[field]=prior[ref][old_key]
                p['field_sources'].setdefault(field,{'status':'prior_reviewed','source':'CHG317'})
            p['source_refs'].append({'id':'CHG317','path':'../results/CHG317_武器工具修订.md'})
        if p['category'] in ('handgun','rifle','assault_rifle','submachine_gun','machine_gun'):
            p['impaling']=True;p['field_sources']['impaling']={'status':'official_category','source':WEAPONS_URL+'#key'}
        elif p['category']=='shotgun':
            p['impaling']=False;p['field_sources']['impaling']={'status':'official_pellets','source':WEAPONS_URL+'#additional-notes'}
        elif official and number!=1:
            p['impaling']='(i)' in official[0]
            p['field_sources']['impaling']={'status':'official_marker','source':'official_weapon_table'}
        if p['category']=='handgun':
            p['base_skill_percent']=20;p['field_sources']['base_skill_percent']={'status':'official','source':SKILLS_URL+'#skill-descriptions'}
        if official and p['category'] in ('handgun','rifle','shotgun','submachine_gun','machine_gun'):
            p['ammo_consumption']={'single':1,'multiple':'one_per_shot','full_auto':'requires_automatic_fire_rules'}
        if official and '(2B' in official[0]:p['barrel_count']=2
        elif official and '(1B)' in official[0]:p['barrel_count']=1
        if p['category']=='shotgun':
            values=re.findall(r'\d+',range_text);damages=damage_text.lower().split('/')
            if len(values)==len(damages) and len(values)>1:
                p['damage_bands']=[{'up_to':int(d),'unit':p['range_unit'],'damage_formula':expr} for d,expr in zip(values,damages)]
            gauge=next((g for g in (10,12,16,20) if raw['name'].startswith(str(g))),None)
            if gauge:
                extra={10:7,12:6,16:5,20:4}[gauge]
                p['ammunition_variants']=[{'id':'pellets','impaling':False,'damage_bands':deepcopy(p['damage_bands'])},
                    {'id':'solid_slug','damage_formula':'1d10+'+str(extra),'db_mode':'none','range_value':50,'range_unit':'yard','impaling':True,'source':WEAPONS_URL+'#additional-notes'}]
        radius=re.fullmatch(r'(\d*d\d+(?:\+\d+)?)/(\d+)码',damage_text,re.I)
        if radius:
            p['damage_formula']=radius[1].lower();p['area_effect']={'radius':int(radius[2]),'unit':'yard',
                'damage_multipliers_at_radius':[{'radius_multiplier':1,'damage_multiplier':'1'},{'radius_multiplier':2,'damage_multiplier':'1/2'},{'radius_multiplier':3,'damage_multiplier':'1/4'}],
                'falloff_source':WEAPONS_URL+'#key','radius_source':'legacy_weapons','execution':'not_implemented'}
        if number==10:p['special_effects'].append({'effect':'garrote','requires':'escape_maneuver_and_per_round_damage','source':WEAPONS_URL+'#additional-notes','execution':'not_implemented'})
        if number in (19,46):p['issues'].append({'field':'identity','resolution':'needs_manual_source','note':'公开表的Shuriken/.22 Bolt-Action与原目录苦无/.22杠杆式并非已确认同一武器，未按顺序覆盖。'})
        if number in (82,88):p['issues'].append({'field':'official_row_layout','resolution':'retain_legacy','note':'官方公开行存在列错位，未把错位字段解析成正式值。'})
        if number==27:p['issues'].append({'field':'damage_formula','resolution':'needs_manual_source','note':'原式halfSTR不是已核伤害加值表达式，保留原文，不自动替换为halfDB。'})
        if p['range_formula'] and p['range_formula']=='STR':p['issues'].append({'field':'range_formula','resolution':'needs_manual_source','note':'原表缺少除数/单位依据，未默认改成STR/5。'})
        p['rule_tags']=['weapon_skill','damage_bonus' if p['db_mode']!='none' else 'no_damage_bonus']
        if p['impaling']:p['rule_tags'].append('impaling')
        if p['category'] in ('handgun','rifle','shotgun','assault_rifle','submachine_gun','machine_gun','bow','special_projectile'):p['rule_tags'].append('ranged_attack')
        if p['special_effects']:p['rule_tags'].append('special_effects')
        if p['area_effect']:p['rule_tags'].append('area_damage')
        unknown=['uses_per_round_text','impaling']
        if p['range_kind'] in ('unresolved',):unknown.append('range_kind')
        if p['range_kind'] in ('fixed','formula','bands') and p['range_unit'] is None:unknown.append('range_unit')
        if p['range_formula']=='STR':unknown.append('range_formula')
        if p['damage_formula'] is None and not p['damage_bands'] and not p['special_effects']:unknown.append('damage_formula')
        if p['db_mode']=='unresolved':unknown.append('db_mode')
        if official and not official[7]:unknown.append('malfunction_threshold')
        p['unresolved_fields']=[f for f in dict.fromkeys(unknown) if p.get(f) is None or f in ('range_unit','range_formula','range_kind','db_mode')]
        p['unresolved_fields'].extend(['reload_profile'] if p['category'] in ('handgun','rifle','shotgun','assault_rifle','submachine_gun','machine_gun','bow') else [])
        p['field_sources'].setdefault('skill_key',{'status':'normalized_legacy','source':'legacy_weapons','rule_mapping':SKILLS_URL})
        for f in ('damage_formula','db_mode','impaling','range_kind','range_value','range_unit','range_formula','damage_bands','uses_per_round_text','attack_modes','ammo_capacity_options','ammo_capacity_text','ammo_kind','ammo_consumption','barrel_count','reload_profile','malfunction_threshold','cost_1920s','cost_modern','common_eras'):
            p['field_sources'].setdefault(f,{'status':'unknown' if p.get(f) is None else 'retained_legacy','source':'legacy_weapons'})
        p['record_sha256']=digest(p);validate_profile(p);result.append(p)
    unarmed={'id':'unarmed','name':'徒手','skill_used':'格斗（斗殴）','damage':'1d3+DB','use_range':'接触','penetration':None,
             'ammo_capacity':'-','price_1920s':None,'price_modern':None,'malfunction_rating':None,'common_era':'全部'}
    # Same complete schema, not a synthetic legacy table row or new actor value.
    template=deepcopy(next(p for p in result if p['weapon_id']=='weapon_008'))
    template.update(weapon_id='unarmed',name='徒手',aliases=['Unarmed'],category='unarmed',damage_formula='1d3',db_mode='full',impaling=False,
        base_skill_percent=None,ammo_capacity_options=[],ammo_capacity_text='-',ammo_kind=None,ammo_consumption={},
        barrel_count=None,reload_profile={'status':'not_applicable'},malfunction_threshold=None,malfunction_profile={},
        cost_1920s=None,cost_modern=None,cost_currency=None,common_eras=['all'],verification_status='unarmed_reference',
        unresolved_fields=[],issues=[],legacy_source={},source_refs=[{'id':'official_unarmed','url':COMBAT_URL+'#weapons-and-damage'}])
    template['field_sources']={f:{'status':'official_unarmed','source':'official_unarmed'} for f in ('skill_key','damage_formula','db_mode','impaling','uses_per_round_text','range_kind')}
    template.pop('record_sha256');template['record_sha256']=digest(template);validate_profile(template);result.append(template)
    return apply_adjudications(enrich_handbook(result))

def enrich_handbook(profiles):
    """Supplement indexed book text; official public values take precedence."""
    path=Path(__file__).with_name('data')/'handbook_fields.json'
    if not path.exists():return profiles
    supplement=json.loads(path.read_text(encoding='utf-8'))
    for p in profiles:
        extra=supplement['weapons'].get(p['weapon_id'])
        if extra is None:continue
        official_sources={key:deepcopy(value) for key,value in p['field_sources'].items()
                          if value.get('status','').startswith('official')}
        ref={'id':'handbook_transcription','url':supplement['base_url']+str(extra['page'])+'/',
             'book':'Call of Cthulhu Investigator Handbook, 7th edition','page':extra['page'],
             'verification':'indexed_text_not_original_pdf_visual'}
        p['source_refs'].append(ref)
        p['issues']=[i for i in p['issues'] if i['field']!='official_row_layout']
        p['unresolved_fields']=[f for f in p['unresolved_fields'] if f!='reload_profile']
        if p['verification_status']=='partial':p['verification_status']='handbook_transcribed'
        for name,value in extra.get('fields',{}).items():
            if name=='uses_per_round_text':
                if p[name] is not None and p[name].lower()!=value.lower() and p['field_sources'].get(name,{}).get('status')=='official':
                    p['issues'].append({'field':name,'existing':p[name],'handbook':value,'resolution':'retain_official_with_conflict'})
                    p['unresolved_fields'].extend(['uses_per_round_text','attack_modes']);continue
                p.update(_uses(value));p['unresolved_fields']=[f for f in p['unresolved_fields'] if f!='uses_per_round_text']
            elif name=='range_text':
                kind,amount,unit,formula=_range(value)
                existing=p['field_sources'].get('range_unit',{}).get('status')=='official'
                if existing and (p['range_kind'],p['range_value'],p['range_unit'],p['range_formula'])!=(kind,amount,unit,formula):
                    p['issues'].append({'field':'range','existing':[p['range_kind'],p['range_value'],p['range_unit'],p['range_formula']],
                        'handbook':[kind,amount,unit,formula],'resolution':'retain_official_with_conflict'})
                    p['unresolved_fields'].append('range_source_conflict');continue
                p.update(range_kind=kind,range_value=amount,range_unit=unit,range_formula=formula)
                if unit or kind in ('touch','placed'):
                    p['unresolved_fields']=[f for f in p['unresolved_fields'] if f not in ('range_unit','range_formula','range_kind')]
                p['field_sources']['range_unit']={'status':'primary_book_transcription','source':'handbook_transcription'}
                continue
            elif name=='impaling' and p[name] is not None and p[name]!=value:
                status=p['field_sources'].get(name,{}).get('status','')
                if status.startswith('official'):
                    p['issues'].append({'field':name,'existing':p[name],'handbook':value,'resolution':'retain_official_with_conflict'})
                    p['unresolved_fields'].append(name);continue
                p['issues'].append({'field':name,'previous_binding':p[name],'handbook':value,'resolution':'primary_book_value_runtime_unchanged'})
                p[name]=value
            elif p.get(name)!=value and p['field_sources'].get(name,{}).get('status','').startswith('official'):
                p['issues'].append({'field':name,'existing':p.get(name),'handbook':value,'resolution':'retain_official_with_conflict'})
                p['unresolved_fields'].append(name);continue
            else:p[name]=value
            p['field_sources'][name]={'status':'primary_book_transcription','source':'handbook_transcription'}
            if value is not None:p['unresolved_fields']=[f for f in p['unresolved_fields'] if f!=name]
        if extra.get('identity_pending'):
            p['verification_status']='source_conflict';p['unresolved_fields'].append('identity')
        if extra.get('source_note'):p['issues'].append({'field':'source_note','note':extra['source_note'],'resolution':'explicitly_retained'})
        for name in extra.get('not_applicable_fields',[]):
            p['field_sources'][name]={'status':'not_applicable','source':'handbook_transcription'}
            p['unresolved_fields']=[f for f in p['unresolved_fields'] if f!=name]
        if p['category'] in ('assault_rifle','machine_gun'):
            for mode in p['attack_modes']:
                mode['skill_key']='submachine_gun' if p['category']=='assault_rifle' and mode['mode'] in ('burst','full_auto') else 'rifle_shotgun' if p['category']=='machine_gun' and mode['mode'] in ('single','multiple') else p['skill_key']
                if p['category']=='machine_gun' and mode['mode'] in ('single','multiple'):mode['requires_bipod']=True
        else:
            for mode in p['attack_modes']:mode['skill_key']=p['skill_key']
        if p['category']=='shotgun':
            for mode in p['attack_modes']:
                if mode['mode']=='two_barrels':
                    mode.update(second_shot_same_target_penalty=0,second_shot_different_target_penalty=1)
        if p['weapon_id']=='weapon_005':p['fumble_profile']={'fumble_chance_multiplier':2,'source':ref['url'],'execution':'not_implemented'}
        p['capacity_profile']=_capacity_profile(p['ammo_capacity_text'])
        if p['malfunction_threshold'] is None:p['malfunction_profile']={}
        for band in p['damage_bands']:band['unit']=p['range_unit']
        for variant in p['ammunition_variants']:
            if variant['id']=='pellets':variant['damage_bands']=deepcopy(p['damage_bands'])
        p['rule_tags']=[t for t in p['rule_tags'] if t!='impaling']
        if p['impaling']:p['rule_tags'].append('impaling')
        # Reload procedure is contextual; no universal per-weapon time is invented.
        if p['reload_profile'].get('status')=='not_verified':
            p['reload_profile']={'status':'contextual_rule_procedure','source':WEAPONS_URL+'#additional-notes','rounds_per_attack':p['rounds_per_attack'],
                                 'note':'武器表间隔已记录；具体装填操作需按当前弹药/持有和规则另行判断，不能把间隔直接当全部装填规则。'}
        p['unresolved_fields']=list(dict.fromkeys(p['unresolved_fields']))
        # CHG320: different source text remains visible, but no longer blocks a
        # field whose official value the user explicitly selected as authority.
        resolved=[]
        for issue in p['issues']:
            if issue.get('resolution')!='retain_official_with_conflict':continue
            issue['resolution']='official_authoritative'
            issue['decision']='CHG320_user_official_precedence'
            field=issue['field'];resolved.append(field)
            cleared={'range':['range_source_conflict'],
                     'uses_per_round_text':['uses_per_round_text','attack_modes']}.get(field,[field])
            p['unresolved_fields']=[f for f in p['unresolved_fields'] if f not in cleared]
        if resolved:
            for issue in p['issues']:
                if issue['field']=='source_note':
                    issue['note']='手册转录与官方公开值不同；按用户CHG320决定采用官方值，差异仅保留作来源对照。'
            p['verification_status']='official_matched'
        # Equal book cells corroborate an official source; they do not demote it.
        p['field_sources'].update(official_sources)
        for field in resolved:
            names={'range':['range_kind','range_value','range_unit','range_formula'],
                   'uses_per_round_text':['uses_per_round_text','attack_modes']}.get(field,[field])
            for name in names:
                p['field_sources'][name]['authority_decision']='CHG320_user_official_precedence'
        p.pop('record_sha256');p['record_sha256']=digest(p);validate_profile(p)
    return profiles

def apply_adjudications(profiles):
    """Apply the approved review, distinguishing inference from direct sources."""
    path=Path(__file__).with_name('data')/'adjudications.json'
    approved=json.loads(path.read_text(encoding='utf-8'))
    if approved['status']!='approved' or approved['target_definition_revision']!=REVISION:
        raise ValueError('当前资料裁定尚未批准或修订不匹配。')
    cases={c['id']:c for c in approved['cases']}
    if len(cases)!=len(approved['cases']):raise ValueError('裁定ID重复。')
    for p in profiles:
        case=cases.get(p['weapon_id'])
        if case is None:continue
        patch=case['patch']
        protected={'weapon_id','legacy_source','record_sha256','definition_revision','field_sources','issues','source_refs','unresolved_fields'}
        if not set(patch)<=set(p) or set(patch)&protected:raise ValueError('裁定包含不允许覆盖的字段。')
        p.update(deepcopy(patch))
        p['verification_status']='adjudicated'
        p['unresolved_fields']=[f for f in p['unresolved_fields'] if f not in case['current_pending']]
        decision={'id':'CHG322','kind':'user_approved_adjudication','review_sha256':approved['source_review_sha256'],
                  'path':'../docs/待核武器裁定审阅稿.html#'+p['weapon_id'],
                  'basis_kind':case['kind'],'summary':case['summary'],'boundary':case['boundary']}
        p['source_refs'].append(decision)
        for key in case['sources']:
            source=approved['sources'][key]
            if not any(r.get('url')==source['url'] for r in p['source_refs']):
                p['source_refs'].append({'id':key,'url':source['url'],'scope':source['scope']})
        for field in patch:
            previous=deepcopy(p['field_sources'].get(field))
            p['field_sources'][field]={'status':'user_approved_adjudication','source':'CHG322',
                'basis_kind':case['kind'],'review_sha256':approved['source_review_sha256']}
            if previous:p['field_sources'][field]['previous_source']=previous
        for issue in p['issues']:
            if issue.get('resolution') in ('needs_manual_source','explicitly_retained'):
                issue['previous_resolution']=issue['resolution']
                issue['resolution']='user_approved_adjudication'
                issue['decision']='CHG322'
                issue['note_scope']='historical_reason_before_approved_adjudication'
        p['issues'].append({'field':'adjudication','resolution':'user_approved_adjudication',
                           'decision':'CHG322','summary':case['summary'],'reason':case['reason'],'boundary':case['boundary']})
        # Persist the accepted explosive value together with its restrictions.
        if case['kind']=='分类标记适用裁定':
            condition={'effect':'conditional_impaling','requires_applicable_initiating_attack_roll':True,
                       'preparation_or_trigger_roll_is_attack':False,'no_attack_roll_damage':'ordinary_area_damage',
                       'source':'CHG322','note':case['boundary'],'execution':'not_implemented'}
            p['special_effects'].append(condition)
            p['field_sources']['special_effects']={'status':'user_approved_adjudication','source':'CHG322','scope':'conditional_impaling'}
            for mode in p['attack_modes']:
                mode['requires_applicable_initiating_attack_roll_for_impaling']=True
                mode['requires_attack_roll_distinct_from_preparation_or_trigger']=True
            p['field_sources']['attack_modes']={'status':'user_approved_adjudication','source':'CHG322','scope':'conditional_impaling'}
        p['rule_tags']=[t for t in p['rule_tags'] if t not in ('impaling','damage_bonus','no_damage_bonus')]
        p['rule_tags'].append('no_damage_bonus' if p['db_mode']=='none' else 'damage_bonus')
        if p['impaling']:p['rule_tags'].append('impaling')
        if case['kind']=='分类标记适用裁定':p['rule_tags'].append('conditional_impaling')
        p.pop('record_sha256');p['record_sha256']=digest(p);validate_profile(p)
    return profiles


def validate_profile(p):
    if p['skill_key'] not in LABELS or p['db_mode'] not in ('none','full','half','unresolved'):raise ValueError('Invalid rule binding')
    if p['impaling'] is not None and type(p['impaling']) is not bool:raise ValueError('Impaling must be boolean or unresolved')
    for f in ('base_skill_percent','malfunction_threshold'):
        if p[f] is not None and (type(p[f]) is not int or not 1<=p[f]<=100):raise ValueError('Invalid percentile attribute: '+f)
    if p['attacks_per_round_max'] is not None and p['attacks_per_round_min'] is not None and p['attacks_per_round_max']<p['attacks_per_round_min']:raise ValueError('Invalid uses per round')
    for f in JSON_FIELDS:
        if not isinstance(p[f],(list,dict)):raise ValueError('Invalid structured attribute: '+f)
    value={k:v for k,v in p.items() if k not in ('record_sha256','updated_at')}
    if p['record_sha256']!=digest(value):raise ValueError('Definition fingerprint mismatch')
    return p
