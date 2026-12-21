"""Deterministic director reading view. Never an authority for rule settlement."""
import json
import re
from . import names, weapons

ATTRIBUTES=('str','dex','con','siz','int','pow','edu','app','luck')
STATUS={'active':'未记录失能伤势','unconscious':'昏迷','dying':'濒死','dead':'死亡'}

def actor_view(state,catalogue=None):
    catalogue=catalogue or weapons._catalogue()
    return {ref:{'name':a['name'],'side':a['side'],'controller':a['controller'],
        'status':a['status'],'can_participate':a['can_participate'],
        'condition':'重伤' if a['major_wound'] else '受伤' if a['hp']<a['max_hp'] else '未受伤',
        'equipment':{'current':names.item_labels(state,catalogue,ref)[a['weapon_ref']],
                     'held':[label for key,label in names.item_labels(state,catalogue,ref).items()
                             if key!=a['weapon_ref'] and state['weapons'].get(key,{}).get('profile_ref')!='unarmed']}}
        for ref,a in state['actors'].items()}

LABELS={
 'protocol':'协议','request_kind':'请求性质','round':'当前战斗轮次（尚未结束，0 为轮前）','due_reminders':'本次轮末到期，剩余 0 次的事项已自动移除','rules':'行动规则要点',
 'rule_explanations':'可引用规则主题','weapon_types':'可绑定的武器类型',
 'check_names':'共用检定名称目录','missing_check_data':'已知数据缺项',
 'action_capabilities':'能力与边界','actors':'人物概况','weapons':'实际武器与持有记录','objects':'已记录物件',
 'active_schedules':'尚未到期的安排（next_boundary 为触发轮末）','resolution':'本次后果复核',
 'scene_setup':'开场时的交接资料（主持私用）','story_items':'交接物品的当前归属','opening_task':'轮前待办',
 'opening':'开场背景','history_summary':'此前历史总结（以最新程序状态为准）',
 'history':'最近已保存对话','previous_results':'此前实际结果',
 'current_command_results':'本次操作实际结果','exchange':'当前交锋','confirmation':'当前确认卡',
 'pending_decision':'当前待办','player_action_used':'是否已承接本次玩家决定',
 'unheld_equipment':'已登记且无人持有的装备',
 'player_attributes':'玩家自身数值（仅询问）','player_weapons':'玩家持有武器（仅询问）',
 'public_state':'公开局面（仅询问）','player_request':'玩家原话与原始命令',
}
ORDER=list(LABELS)
COLS=('ref','name','side','controller','status','condition','weapon_ref','skills','attribute_keys')

def scalar(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))

def key_text(key):
    return key if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*',str(key)) else scalar(str(key))

def block(value,indent=0):
    """Small readable indented lists, with quoted scalars preserving exact refs."""
    pad=' '*indent;lines=[]
    if isinstance(value,dict) and value:
        entries=[(key_text(k)+':',v) for k,v in sorted(value.items())]
    elif isinstance(value,list) and value:
        entries=[('-',v) for v in value]
    else:return [pad+scalar(value)]
    for label,v in entries:
        if isinstance(v,(list,dict)) and v:
            lines.append(pad+label);lines.extend(block(v,indent+2))
        elif isinstance(v,str) and '\n' in v:
            trailing=v.endswith('\n');lines.append(pad+label+(' |+' if trailing else ' |-'))
            content=v.split('\n');content=content[:-1] if trailing else content
            lines.extend(' '*(indent+2)+s for s in content)
        else:lines.append(pad+label+' '+scalar(v))
    return lines

def cell(value):
    return str(value).replace('\\','\\\\').replace('|','\\|').replace('\n',' ')

UPDATE_LABELS={
    "actors":"人物更新（按编号替换）",
    "active_schedules":"新增或更新的安排",
    "removed_schedules":"已移除的安排编号",
    "current_command_results":"本次新增的实际结果",
}


def context_update(previous,current):
    """Compare director-visible state, never private actor data or prose."""
    update={key:current[key] for key in ("round","pending_decision","player_action_used")}
    for key in ("opening_task","weapon_types","story_items"):
        if key in current and current[key]!=previous.get(key):
            update[key]=current[key]
    actors={ref:a for ref,a in current["actors"].items() if previous["actors"].get(ref)!=a}
    if actors:
        update["actors"]=actors
    key="active_schedules"
    if key in current:
        old={item["id"]:item for item in previous[key]}
        new={item["id"]:item for item in current[key]}
        changed=[v for k,v in new.items() if old.get(k)!=v]
        removed=[ref for ref in old if ref not in new]
        if changed:
            update[key]=changed
        if removed:
            update["removed_schedules"]=removed
    # Explicitly clear an old exchange, confirmation, resolution or empty ground.
    for key in ("exchange","confirmation","resolution","missing_check_data","check_names"):
        if current[key]!=previous[key]:
            update[key]=current[key]
    if sorted(current.get("unheld_equipment",[]))!=sorted(previous.get("unheld_equipment",[])):
        update["unheld_equipment"]=current.get("unheld_equipment",[])
    # Event ids are append-only within one operation. Already shown results stay
    # in the conversation even if later equipment changes alter their labels.
    added=current["current_command_results"][len(previous["current_command_results"]):]
    if added:
        update["current_command_results"]=added
    if "due_reminders" in current:
        update["due_reminders"]=current["due_reminders"]
    return update


def render_context(context,*,update=False):
    if update:
        parts=['# 本次主持更新','未列出的状态沿用上文。按编号更新，已解除或移除的条目失效。']
    else:
        parts=['# 本次主持材料','技能、属性和装备按名称填写；需要引用人物或已有事项时使用材料中的标识。实际数值与装备实例由程序维护。']
    for key in [*(k for k in ORDER if k in context),*(k for k in context if k not in LABELS)]:
        label=UPDATE_LABELS.get(key,LABELS.get(key,key)) if update else LABELS.get(key,key)
        value=context[key];parts.append(f'## {label} [{key}]')
        if key=='actors':
            for ref,a in value.items():
                control='玩家' if a['controller']=='player' else '同伴NPC' if a['side']=='pc' else '敌对NPC'
                participation='参战' if a['can_participate'] else '暂不参战'
                parts.append(f"{a['name']}（{ref}）｜{control}｜{participation}｜{STATUS[a['status']]}｜{a['condition']}\n"
                             '- 当前使用：'+a['equipment']['current']+'\n'
                             '- 另持有：'+('、'.join(a['equipment']['held']) or '无'))
            if not update:parts.append('均可按“徒手”选择自己的徒手动作。名称目录不是擅长清单，缺项不等于数值为0；简单可行行动不强加检定。')
        elif key in ('rules','protocol','request_kind'):
            parts.append(str(value))
        else:parts.append('\n'.join(block(value)))
    return '\n\n'.join(parts)+'\n'

def render_feedback(result,*,previous=None):
    basic={k:v for k,v in result.items() if k!='current'}
    text='# 工具执行结果\n'+ '\n'.join(block(basic))+'\n'
    if 'current' in result:
        view=result['current']
        if previous is not None:
            view=context_update(previous,view)
        text+='\n'+render_context(view,update=previous is not None)
    return text

def model_result(result,state,catalogue):
    """Actual outcomes remain, internal equipment identity/bindings do not."""
    hidden={'profile_ref','weapon_ref','item_ref','definition_sha256','definition_revision',
            'holder','equipped','supported','actor_revision','item_revision','skill_key','target','exchange_reason'}
    def project(value):
        if isinstance(value,list):return [project(v) for v in value]
        if not isinstance(value,dict):return value
        out={k:project(v) for k,v in value.items() if k not in hidden}
        if 'item_ref' in value:
            item=state['weapons'].get(value['item_ref']) or state['objects'].get(value['item_ref'])
            if item:out['item_name']=names.item_name(item,catalogue)
        return out
    return project(result)

def model_confirmation(state,engine,catalogue,*,sid=None):
    card=engine.confirmation(state,sid=sid)
    if card is None:return None
    card=dict(card)
    card['available_buttons']=['继续结算' if card.get('roll_saved') else '确认本次掷骰']
    if card['modifiable']:
        card['available_buttons'].append('取消本次检定' if state.get('prelude') else '返回修改')
    ref=card.pop('weapon_ref',None)
    if ref:card['weapon_name']=names.item_labels(state,catalogue,'0')[ref]
    card.pop('skill_key',None)
    if 'statistic' in card:
        card['statistic']={**names.ATTRIBUTES,**names.skill_labels(state)}.get(card['statistic'],card['statistic'])
    return card

def model_exchange(state):
    ex=state['exchange']
    if ex is None:return None
    out={k:v for k,v in ex.items() if k not in ('attack_binding','defense_binding','attack_weapon','defense_weapon')}
    # The original plan stays internal once the exchange roll has been resolved.
    if (state.get("resolution") or {}).get("exchange"):
        out.pop("on_success",None)
    # The binding records this exchange even if a consequence changed ownership.
    for field,binding in (('attack_weapon','attack_binding'),('defense_weapon','defense_binding')):
        if ex.get(field):
            out[field+'_name']=ex[binding]['weapon_name']
    return out
