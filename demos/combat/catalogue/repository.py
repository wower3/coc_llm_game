"""Single additional MySQL reference table; existing weapons/rooms stay intact."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import re

import pymysql
from src_test.config.settings import load_settings
from .definitions import JSON_FIELDS, DECIMAL_FIELDS, LABELS, decimal_text, digest, validate_profile

TABLE='combat_weapon_profiles'
SCHEMA=Path(__file__).with_name('schema.sql')
DATA=Path(__file__).with_name('data')/'weapon_profiles.json'

@contextmanager
def connection(*,readonly=True,settings=None):
    cfg=settings or load_settings().database;cfg.require_connection()
    db=pymysql.connect(host=cfg.host,port=cfg.port,user=cfg.user,password=cfg.password,database=cfg.database,
        charset='utf8mb4',cursorclass=pymysql.cursors.DictCursor,connect_timeout=5,read_timeout=20,write_timeout=20)
    try:
        if readonly:
            with db.cursor() as cursor:cursor.execute('START TRANSACTION READ ONLY')
        yield db
    finally:
        db.rollback();db.close()

def decode(row):
    if row is None:return None
    p={k:v for k,v in row.items() if k!='updated_at'}
    for f in JSON_FIELDS:
        if isinstance(p[f],(str,bytes)):p[f]=json.loads(p[f])
    for f in DECIMAL_FIELDS:p[f]=decimal_text(p[f])
    if p['impaling'] is not None:p['impaling']=bool(p['impaling'])
    return validate_profile(p)

class WeaponCatalogue:
    def __init__(self,db):self.db=db

    def get(self,weapon_id):
        if not isinstance(weapon_id,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',weapon_id):raise ValueError('武器ID格式无效。')
        with self.db.cursor() as c:
            c.execute('SELECT * FROM combat_weapon_profiles WHERE weapon_id=%s',(weapon_id,))
            return decode(c.fetchone())

    def search(self,text,*,limit=20):
        if not isinstance(text,str) or not text.strip() or len(text)>160:raise ValueError('查询名称不能为空且最多160字符。')
        if type(limit) is not int or not 1<=limit<=100:raise ValueError('查询数量必须为1—100。')
        pattern='%'+text.replace('=','==').replace('%','=%').replace('_','=_')+'%'
        with self.db.cursor() as c:
            c.execute("SELECT * FROM combat_weapon_profiles WHERE name LIKE %s ESCAPE '=' OR skill_label LIKE %s ESCAPE '=' OR skill_key LIKE %s ESCAPE '=' OR CAST(aliases AS CHAR CHARACTER SET utf8mb4) LIKE %s ESCAPE '=' ORDER BY weapon_id LIMIT %s",(pattern,pattern,pattern,pattern,limit))
            return [decode(r) for r in c.fetchall()]

    def all(self):
        with self.db.cursor() as c:
            c.execute('SELECT * FROM combat_weapon_profiles ORDER BY weapon_id')
            return [decode(r) for r in c.fetchall()]

    def check_inputs(self,weapon_id,actor,*,mode=None):
        p=self.get(weapon_id)
        if p is None:raise ValueError('武器定义不存在。')
        return check_inputs(p,actor,mode=mode)

def check_inputs(profile,actor,*,mode=None):
    """Read current personal skill; this query does not authorize/roll an attack."""
    validate_profile(profile)
    modes=profile['attack_modes']
    if mode is not None:
        selected=next((m for m in modes if m['mode']==mode),None)
        if selected is None:raise ValueError('该武器没有已记录的所选攻击模式。')
    else:
        selected=next((m for m in modes if m['mode'] in ('single','standard','one_barrel')),modes[0] if len(modes)==1 else None)
    key=(selected or {}).get('skill_key',profile['skill_key']);skills=actor.get('skills',{});value=skills.get(key)
    label=LABELS[key]
    if type(value) is not int or value<1:raise ValueError('人物当前skills缺少有效的'+label+'，不回退其他技能或资料表基础几率。')
    return {'weapon_id':profile['weapon_id'],'definition_revision':profile['definition_revision'],
        'definition_sha256':profile['record_sha256'],'skill_key':key,'skill_label':label,
        'target':value,'hard':value//2,'extreme':value//5,'actor_revision':actor.get('revision'),
        'attack_mode':(selected or {}).get('mode'),'mode_conditions':{k:v for k,v in (selected or {}).items() if k.startswith('requires')},
        'definition_status':profile['verification_status'],'unresolved_fields':deepcopy(profile['unresolved_fields']),
        'rule_constraints':deepcopy([s for s in profile['special_effects'] if s.get('effect')=='conditional_impaling']),
        'purpose':'reference_only_not_roll_or_possession_permission'}

def load_document(path=DATA):
    doc=json.loads(Path(path).read_text(encoding='utf-8'))
    records=doc['profiles'];ids=[r['weapon_id'] for r in records]
    if len(ids)!=len(set(ids)):raise ValueError('资料包含重复武器ID。')
    for p in records:validate_profile(p)
    if doc['profiles_sha256']!=digest(records):raise ValueError('资料总指纹不匹配。')
    return doc

def install(db,document):
    """Create target only. Matching rows replay; conflicting rows never overwrite."""
    records=document['profiles']
    if not records or len({p['weapon_id'] for p in records})!=len(records):raise ValueError('资料必须非空且武器ID不能重复。')
    for p in records:validate_profile(p)
    if document['profiles_sha256']!=digest(records):raise ValueError('资料总指纹不匹配。')
    with db.cursor() as c:
        c.execute('SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=%s',(TABLE,))
        exists=c.fetchone() is not None
        if not exists:c.execute(SCHEMA.read_text(encoding='utf-8'))
    existing={p['weapon_id']:p for p in WeaponCatalogue(db).all()}
    for p in records:
        if p['weapon_id'] in existing and p!=existing[p['weapon_id']]:
            raise ValueError('资料表已有不同内容，未覆盖：'+p['weapon_id'])
    pending=[p for p in records if p['weapon_id'] not in existing]
    if pending:
        columns=list(pending[0]);assert all(set(p)==set(columns) for p in pending)
        # Column names come only from our validated generated schema, not input.
        actual_columns=[]
        with db.cursor() as c:
            c.execute('SELECT column_name FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name=%s ORDER BY ordinal_position',(TABLE,))
            actual_columns=[r.get('column_name',r.get('COLUMN_NAME')) for r in c.fetchall()]
        if set(columns)!=set(actual_columns)-{'updated_at'}:raise ValueError('新增表的字段与资料不一致。')
        sql='INSERT INTO '+TABLE+' ('+','.join('`'+col+'`' for col in columns)+') VALUES ('+','.join(['%s']*len(columns))+')'
        values=[[json.dumps(p[col],ensure_ascii=False,sort_keys=True) if col in JSON_FIELDS else p[col] for col in columns] for p in pending]
        with db.cursor() as c:c.executemany(sql,values)
        db.commit()
    return {'table':TABLE,'created':not exists,'inserted':len(pending),'unchanged':len(records)-len(pending),'total_rows':len(existing)+len(pending)}


def replace_document(db,document,*,expected_hashes):
    """Explicit atomic revision update, guarded by all previously reviewed rows.

    No upsert, table recreation, or changes to any other table. A changed row
    aborts the whole revision. Replaying an already applied document is safe.
    """
    records=document['profiles']
    if not records or len({p['weapon_id'] for p in records})!=len(records):
        raise ValueError('资料必须非空且武器ID不能重复。')
    for p in records:validate_profile(p)
    if document['profiles_sha256']!=digest(records):raise ValueError('资料总指纹不匹配。')
    wanted={p['weapon_id']:p for p in records}
    if set(expected_hashes)!=set(wanted):raise ValueError('旧指纹集合必须完整对应本次资料。')
    try:
        with db.cursor() as c:
            c.execute('SELECT * FROM combat_weapon_profiles ORDER BY weapon_id FOR UPDATE')
            existing={p['weapon_id']:p for p in (decode(r) for r in c.fetchall())}
        if set(existing)!=set(wanted):raise ValueError('资料表记录集合已变化，整版更新取消。')
        for key,current in existing.items():
            if current!=wanted[key] and current['record_sha256']!=expected_hashes[key]:
                raise ValueError('资料表旧指纹已变化，整版更新取消：'+key)
        # Existing validated column names, never interpolated input keys.
        columns=[key for key in next(iter(existing.values())) if key!='weapon_id']
        if any(set(p)!=set(existing[p['weapon_id']]) for p in records):
            raise ValueError('资料字段集合已变化，整版更新取消。')
        changed=[p for p in records if existing[p['weapon_id']]!=p]
        sql='UPDATE combat_weapon_profiles SET '+','.join('`'+k+'`=%s' for k in columns)+',updated_at=CURRENT_TIMESTAMP(6) WHERE weapon_id=%s AND record_sha256=%s'
        with db.cursor() as c:
            for p in changed:
                values=[json.dumps(p[k],ensure_ascii=False,sort_keys=True) if k in JSON_FIELDS else p[k] for k in columns]
                c.execute(sql,values+[p['weapon_id'],existing[p['weapon_id']]['record_sha256']])
                if c.rowcount!=1:raise ValueError('资料行写入竞争，整版更新取消。')
        db.commit()
        return {'table':TABLE,'updated':len(changed),'unchanged':len(records)-len(changed),'total_rows':len(records)}
    except Exception:
        db.rollback()
        raise
