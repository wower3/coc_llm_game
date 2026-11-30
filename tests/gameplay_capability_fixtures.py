"""Explicit protocol capabilities, not scenario content or human approval."""
from src_test.domain.game.capabilities import GameplayState
from src_test.domain.game.room_state import ItemState
from src_test.service.room_state_service import RoomStateService

def capability_state(character='actor-a',npc='npc-1',source='quote',start=1380,scope='character'):
    return GameplayState.model_validate(dict(clock=dict(start_minute=start,night_start=1080,night_end=360),
      accounts=[dict(id='player_cash',holder=dict(kind='character',id=character),cents=2000),
                dict(id='vendor_cash',holder=dict(kind='npc',id=npc),cents=0)],
      opportunities=[dict(id='once_check',cadence='once',scope=scope,fields=[dict(kind='luck',key='luck')],source_refs=[source]),
                     dict(id='night_check',cadence='night',fields=[dict(kind='luck',key='luck')],source_refs=[source]),
                     dict(id='day_check',cadence='day',fields=[dict(kind='luck',key='luck')],source_refs=[source])]))

def enable_capabilities(work,owner,room='room-a',*,start=1380,scope='character'):
    editor=RoomStateService.for_initialization(work,owner,room,expected_state_version=work.sessions.get(room).state_version)
    editor.put_gameplay(capability_state(start=start,scope=scope))
    editor.put_item('stock',ItemState(name='protocol stock',quantity=3,holder=dict(kind='npc',id='npc-1')))

def evidence(key='fact'):
    return [dict(kind='game_event',id=key)]

def cash_step(**changes):
    result=dict(kind='transfer_cash',from_account='player_cash',to_account='vendor_cash',
                expected_from_cents=2000,expected_to_cents=0,cents=200,evidence=evidence())
    result.update(changes)
    return result

def quantity_step():
    return dict(kind='transfer_quantity',item_id='stock',expected_holder=dict(kind='npc',id='npc-1'),
      expected_quantity=3,quantity=1,destination=dict(kind='character',id='actor-a'),new_item_id='purchase',evidence=evidence())
