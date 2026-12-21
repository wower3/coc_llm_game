"""Deterministic reviewed state changes, with a disposable validation preview."""
from src_test.domain.game.capabilities import (
    AdvanceTime,TransferCash,TransferQuantity,SetCondition,GameplayState,GameplayError,TimedCondition,
)
from src_test.domain.game.room_state import (
    CharacterState,WorldState,NPCState,ItemState,StoredState,StateNotFound,StateInvariantError,
)
from .reward_service import reserved_payers

def _condition(editor,subject,condition,present):
    current=editor.character(subject.id) if subject.kind=='character' else editor.npc(subject.id)
    runtime=current.value.current if subject.kind=='character' else current.value
    conditions=tuple(c for c in runtime.conditions if c!=condition)
    if present:conditions=(*conditions,condition)
    value=type(runtime).model_validate({**runtime.model_dump(mode='json'),'conditions':conditions})
    if subject.kind=='character':editor.update_character(subject.id,value,expected_version=current.version)
    else:editor.put_npc(subject.id,value,expected_version=current.version)

def apply_gameplay(editor,step):
    stored=editor.gameplay()
    state=stored.value
    elapsed=editor.world().value.elapsed_minutes
    if isinstance(step,AdvanceTime):
        if step.expected_elapsed!=elapsed:raise GameplayError('clock_changed')
        world=editor.world()
        new_elapsed=elapsed+step.minutes
        editor.put_world(world.value.model_copy(update={'elapsed_minutes':new_elapsed}),expected_version=world.version)
        expired=[t for t in state.timers if t.until_elapsed<=new_elapsed]
        for timer in expired:_condition(editor,timer.subject,timer.condition,False)
        if expired:
            editor.put_gameplay(state.model_copy(update={'timers':tuple(t for t in state.timers if t.until_elapsed>new_elapsed)}),
                                expected_version=stored.version)
    elif isinstance(step,TransferCash):
        if step.from_account in reserved_payers(state.rewards):
            raise GameplayError('reward_account_requires_claim')
        accounts={a.id:a for a in state.accounts}
        if step.from_account==step.to_account:raise GameplayError('same_cash_account')
        if step.from_account not in accounts or step.to_account not in accounts:raise GameplayError('unknown_cash_account')
        source,dest=accounts[step.from_account],accounts[step.to_account]
        if (source.cents,dest.cents)!=(step.expected_from_cents,step.expected_to_cents):raise GameplayError('cash_changed')
        if step.cents>source.cents:raise GameplayError('insufficient_cash')
        accounts[source.id]=source.model_copy(update={'cents':source.cents-step.cents})
        accounts[dest.id]=dest.model_copy(update={'cents':dest.cents+step.cents})
        editor.put_gameplay(state.model_copy(update={'accounts':tuple(accounts[a.id] for a in state.accounts)}),
                            expected_version=stored.version)
    elif isinstance(step,TransferQuantity):
        source=editor.item(step.item_id)
        if source.value.holder!=step.expected_holder or source.value.quantity!=step.expected_quantity:
            raise GameplayError('item_quantity_or_holder_changed')
        if step.quantity>source.value.quantity:raise GameplayError('insufficient_quantity')
        if step.destination==step.expected_holder or step.new_item_id==step.item_id:raise GameplayError('same_item_destination')
        editor.put_item(step.item_id,source.value.model_copy(update={'quantity':source.value.quantity-step.quantity}),
                        expected_version=source.version)
        editor.put_item(step.new_item_id,source.value.model_copy(update={'quantity':step.quantity,'holder':step.destination}))
    elif isinstance(step,SetCondition):
        current=editor.character(step.subject.id) if step.subject.kind=='character' else editor.npc(step.subject.id)
        runtime=current.value.current if step.subject.kind=='character' else current.value
        if (step.condition in runtime.conditions)!=step.expected_present:raise GameplayError('condition_changed')
        if step.until_elapsed is not None and step.until_elapsed<=elapsed:raise GameplayError('condition_expiry_not_future')
        timers=tuple(t for t in state.timers if (t.subject,t.condition)!=(step.subject,step.condition))
        if step.present and step.until_elapsed is not None:
            timers=(*timers,TimedCondition(subject=step.subject,condition=step.condition,until_elapsed=step.until_elapsed))
        _condition(editor,step.subject,step.condition,step.present)
        editor.put_gameplay(state.model_copy(update={'timers':timers}),expected_version=stored.version)


class StatePreview:
    """Runs the same ordered operations without touching repositories or authority.

    The real editor repeats storage/location/version checks inside the transaction.
    Preview writes are discarded; they never become review evidence or history.
    """
    MODELS={'character':CharacterState,'world':WorldState,'npc':NPCState,
            'inventory':ItemState,'gameplay':GameplayState}
    def __init__(self,states):
        self.rows={(s.namespace,s.entity_id):(s.version,dict(s.payload)) for s in states}
    def _read(self,namespace,key):
        row=self.rows.get((namespace,key))
        if row is None:raise StateNotFound('room state is not initialized')
        model=self.MODELS[namespace]
        return StoredState[model](version=row[0],value=model.model_validate(row[1]))
    def character(self,key):return self._read('character',key)
    def world(self):return self._read('world','current')
    def npc(self,key):return self._read('npc',key)
    def item(self,key):return self._read('inventory',key)
    def encounter(self):
        from src_test.domain.game.encounter_rules import EncounterState
        row = self.rows.get(("gameplay", "encounter"))
        if row is None:
            return None
        return StoredState[EncounterState](version=row[0], value=EncounterState.model_validate(row[1]))

    def put_encounter(self,value,*,expected_version=None):
        self._put("gameplay","encounter",value,expected_version)

    def gameplay(self):return self._read('gameplay','current')
    def _put(self,namespace,key,value,expected_version=None):
        row=self.rows.get((namespace,key))
        if expected_version is None and row is not None:raise StateInvariantError('state already initialized')
        if expected_version is not None and (row is None or row[0]!=expected_version):raise StateInvariantError('record changed')
        self.rows[namespace,key]=(0 if row is None else row[0]+1,value.model_dump(mode='json'))
    def put_world(self,value,*,expected_version=None):self._put('world','current',value,expected_version)
    def put_npc(self,instance_id,value,*,expected_version=None):self._put('npc',instance_id,value,expected_version)
    def put_item(self,instance_id,value,*,expected_version=None):self._put('inventory',instance_id,value,expected_version)
    def put_gameplay(self,value,*,expected_version=None):
        value=GameplayState.model_validate(value.model_dump(mode='json'))
        self._put('gameplay','current',value,expected_version)
    def update_character(self,key,value,*,expected_version):
        original=self.character(key).value
        self._put('character',key,CharacterState(baseline=original.baseline,current=value),expected_version)
    def transfer_item(self,key,expected_holder,destination,*,expected_version):
        item=self.item(key)
        if item.value.holder!=expected_holder:raise StateInvariantError('item holder changed')
        self.put_item(key,item.value.model_copy(update={'holder':destination}),expected_version=expected_version)

class NullMemory:
    def record_occurrence(self,value):pass
    def revise_progress(self,value):pass
    def grant_knowledge(self,value):pass
