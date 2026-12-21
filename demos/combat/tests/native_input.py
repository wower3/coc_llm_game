"""Fixture intent migration; test models still consume only the real public reading view."""
from copy import deepcopy
from demos.combat.src import names

def fixture_call(action, context, item_names=None):
    a=deepcopy(action);kind=a.pop('action_type')
    def item(ref,actor='0'):
        if item_names and ref in item_names:return item_names[ref]
        if ref.startswith('unarmed_'):return '徒手'
        if ref=='ground_knife':return next((n for n in context.get('unheld_equipment',[]) if '刀' in n),'小型刀具')
        who=ref.removeprefix('weapon_') if ref.startswith('weapon_') else actor
        return context['actors'][who]['equipment']['current']
    if kind=='melee_attack':
        if 'weapon_ref' in a:a['weapon_name']=item(a.pop('weapon_ref'),a['actor_ref'])
        return 'declare_melee_attack',a
    if kind in ('dodge','fight_back'):
        if 'weapon_ref' in a:a['weapon_name']=item(a.pop('weapon_ref'))
        return 'respond_to_attack',{'response':kind,**a}
    if kind=='general_check':
        a['statistic']={**names.ATTRIBUTES,**names.SKILLS}.get(a['statistic'],a['statistic'])
        return 'request_combat_check',a
    if kind=='pass':return 'complete_action',a
    if kind=='first_aid':return 'first_aid',a
    if kind=='narrative_action':
        uses=a.pop('uses_action')
        if uses:return 'complete_action',a
        return 'finish_combat_reply',{'reply':a['description']}
    if kind in ('acquire_item','take_item','drop_item','equip_weapon'):
        if 'weapon_ref' in a:a['weapon_name']=item(a.pop('weapon_ref'),a['actor_ref'])
        if 'item_ref' in a:a['item_name']=item(a.pop('item_ref'),a['actor_ref'])
        return 'manage_equipment',{'action':{'action_type':kind,**a}}
    raise ValueError('Unsupported fixture command '+kind)

def call_action(combat,sid,state,work,action,operation):
    """Direct adapter tests may use authoritative fixture refs to express their intent."""
    if work["request_kind"]=="question":
        return combat._tool(sid,state,work,"request_combat_check",{},operation)
    mapping={}
    for who in state['actors']:mapping.update(names.item_labels(state,combat.catalogue,who))
    mapping.update(names.item_labels(state,combat.catalogue,ground=True))
    name,args=fixture_call(action,combat.context(state,work),mapping)
    return combat._tool(sid,state,work,name,args,operation)
