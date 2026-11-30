"""Reserve explicit check opportunities atomically with saved rolls, not plot routing."""
from src_test.domain.game.checks import CheckConflict, PercentilePlan
from src_test.domain.game.capabilities import GameplayState,OpportunityUsage,GameplayError
from src_test.domain.scenario.preparation import digest

def prepare_opportunity(work,session,turn,request):
    if request.opportunity_id is None:return None
    state=work.states.get(session.session_id,'gameplay','current',for_update=True)
    if state is None:raise CheckConflict('gameplay capabilities are not enabled')
    state=GameplayState.model_validate(state.payload)
    policy=next((p for p in state.opportunities if p.id==request.opportunity_id),None)
    if policy is None:raise CheckConflict('unknown opportunity policy')
    if not isinstance(request.plan,PercentilePlan) or request.plan.field not in policy.fields:
        raise CheckConflict('calculation does not match opportunity policy')
    world=work.states.get(session.session_id,'world','current')
    if world is None:raise CheckConflict('world clock is not initialized')
    try:period=state.clock.period(world.payload['elapsed_minutes'],policy.cadence)
    except GameplayError as error:raise CheckConflict(error.code) from None
    actor=turn.character_id if policy.scope=='character' else 'party'
    key='use-'+digest([policy.id,period,actor])
    row=work.states.get(session.session_id,'gameplay',key,for_update=True)
    usage=None if row is None else OpportunityUsage.model_validate(row.payload)
    if usage is not None:
        if (usage.policy_id,usage.period,usage.actor_scope)!=(policy.id,period,actor):raise CheckConflict('opportunity identity differs')
        if len(usage.check_ids)>=policy.limit:raise CheckConflict('opportunity exhausted')
    return key,row,policy,period,actor,usage

def save_opportunity(work,session_id,reservation,check_id):
    if reservation is None:return
    key,row,policy,period,actor,usage=reservation
    value=OpportunityUsage(policy_id=policy.id,period=period,actor_scope=actor,
                           check_ids=(*(usage.check_ids if usage else ()),check_id))
    work.states.put(session_id,'gameplay',key,value.model_dump(mode='json'),
                    expected_version=None if row is None else row.version)

def opportunity_status(work,session_id,character_id,policy_id):
    row=work.states.get(session_id,'gameplay','current')
    if row is None:raise GameplayError('gameplay_not_enabled')
    state=GameplayState.model_validate(row.payload)
    policy=next((p for p in state.opportunities if p.id==policy_id),None)
    if policy is None:raise GameplayError('unknown_opportunity')
    world=work.states.get(session_id,'world','current')
    elapsed=world.payload['elapsed_minutes']
    try:period=state.clock.period(elapsed,policy.cadence)
    except GameplayError:return dict(policy=policy.model_dump(mode='json'),available=False,reason='not_night',used=0)
    actor=character_id if policy.scope=='character' else 'party'
    usage=work.states.get(session_id,'gameplay','use-'+digest([policy.id,period,actor]))
    count=0 if usage is None else len(OpportunityUsage.model_validate(usage.payload).check_ids)
    return dict(policy=policy.model_dump(mode='json'),period=period,used=count,remaining=max(0,policy.limit-count),
                available=count<policy.limit,elapsed_minutes=elapsed)
