"""Round-end schedules. Only fixed mechanical plans generate settlement steps."""
from copy import deepcopy
from .contracts import DemoError
from src_test.domain.dice.trusted import parse_expression


def damage_expression(amount):
    amount = amount.model_dump() if hasattr(amount, 'model_dump') else dict(amount)
    expression = amount.get('dice')
    fixed = expression is None
    if fixed:
        expression = str(amount['fixed'])
    parsed=parse_expression(expression)
    if not fixed and not any(term[1] for term in parsed.terms):
        raise DemoError('invalid_damage：固定伤害请填写fixed；dice须含实际伤害骰。',422)
    if parsed.minimum < 0:
        raise DemoError('invalid_damage：特殊伤害公式不能产生负伤害。', 422)
    return expression, fixed


def validate(state, definition):
    value = definition.model_dump(mode='json') if hasattr(definition, 'model_dump') else deepcopy(definition)
    if value['kind']=='reminder':
        if 'gameover' in state['flow']['ctx']:
            raise DemoError('combat_ended：冲突已结束，不能登记战斗轮次提醒。',422)
        return value
    if value['target_ref'] not in state['actors']:
        raise DemoError('unknown_reference：周期伤害目标不存在。', 422)
    damage_expression(value['amount'])
    return value


def manage(state, operation, ref, definition, reason, source):
    now=state['flow']['G']['round']
    if operation == 'add':
        value = validate(state, definition)
        if ref in state['effects']:
            raise DemoError('duplicate_effect：该事项已经登记。', 422)
        count = value['duration'].get('count')
        state['effects'][ref] = {'id': ref, 'definition': value, 'active': True,
            'created_round': now, 'last_boundary': None, 'next_boundary': now+value['after_rounds']-1,
            'triggered': 0, 'remaining': count, 'reason': reason, 'source_ref': source}
        return ref
    note = state['effects'].get(ref)
    if not note or not note['active']:
        raise DemoError('stale_effect：事项不存在或已经结束，请承接当前记录。', 422)
    if operation == 'end':
        note.update(active=False, change_reason=reason, changed_by=source)
        return ref
    value = validate(state, definition)
    old=note['definition']
    if value['kind']!=old['kind'] or value.get('target_ref')!=old.get('target_ref'):
        raise DemoError('effect_target_changed：变更类型或目标须结束原事项并新增。', 422)
    if value['after_rounds']!=old['after_rounds']:
        note['next_boundary']=now+value['after_rounds']-1
    elif note['triggered'] and value['interval_rounds']!=old['interval_rounds']:
        note['next_boundary']=max(now,note['last_boundary']+value['interval_rounds'])
    if value['duration'] != note['definition']['duration']:
        note['remaining'] = value['duration'].get('count')
    note.update(definition=value, change_reason=reason, changed_by=source)
    return ref


def at_round_end(state, boundary):
    plans,reminders = [],[]
    for note in state['effects'].values():
        if not note['active'] or note['created_round'] > boundary or note['last_boundary'] == boundary:
            continue
        if note['last_boundary'] is not None and note['last_boundary'] > boundary:
            raise DemoError('stale_boundary：效果时点不能回退。', 409)
        if boundary<note['next_boundary']:
            continue
        note['last_boundary'] = boundary
        note['triggered'] += 1
        definition = note['definition']
        note['next_boundary']=boundary+definition['interval_rounds']
        if note['remaining'] is not None:
            note['remaining'] -= 1
            if note['remaining'] == 0:
                note.update(active=False, change_reason='已完成约定触发次数。')
        if definition['kind']=='reminder':
            reminders.append({**({'id':note['id']} if note['active'] else {}),'description':definition['description'],
                              'occurrence':note['triggered'],'remaining':note['remaining']})
            continue
        expression, fixed = damage_expression(definition['amount'])
        plans.append({'id': f"effect_{note['id']}_{boundary}_{note['triggered']}",
            'kind': 'damage', 'actor_ref': None, 'target_ref': definition['target_ref'],
            'expression': expression, 'fixed': fixed, 'impale': False,
            'reason': definition['description'] + '（本次轮末触发）', 'boundary': boundary,
            'schedule_ref': note['id'], 'controller': 'player' if definition['target_ref'] == '0' and not fixed else 'director'})
    return plans,reminders

def close_reminders(state):
    for note in state['effects'].values():
        if note['active'] and note['definition']['kind']=='reminder':
            note.update(active=False,change_reason='本次战斗已结束。')


def active(state):
    return [{'id': e['id'], 'target_ref': e['definition']['target_ref'],
             'description': e['definition']['description'], 'trigger': e['definition']['trigger'],
             'remaining': e['remaining'],'next_boundary':e['next_boundary']}
            for e in state['effects'].values() if e['active'] and e['definition']['kind']=='ongoing_damage']


def director_view(state):
    return [{'id':e['id'],**deepcopy(e['definition']),'remaining':e['remaining'],
            'triggered':e['triggered'],'next_boundary':e['next_boundary'],'last_boundary':e['last_boundary']}
            for e in state['effects'].values() if e['active']]
