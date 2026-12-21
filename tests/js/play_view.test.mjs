import test from 'node:test';
import assert from 'node:assert/strict';
import { validatePlayView } from '../../src_test/front/runtime/play-view.mjs';
import { validateEntryView } from '../../src_test/front/runtime/entry-view.mjs';
const value=()=>({schema_version:'play-view-2',session:{session_id:'room',scenario_id:'test',scenario_version:'1',rules_version:'test',state_version:2},current:{busy:false,turn:null},case_status:{status:'open'}});
const turn=()=>({turn_id:'turn',command_id:'command',character_id:'actor',status:'completed',revision:2,base_state_version:1,result_state_version:2,pending:null,
  processing:{director:'succeeded',narration:'queued',publication:'not_queued',needs_attention:false}});
test('combined play view preserves its one version and does not invent a turn',()=>{
  const [room,current]=validatePlayView(value(),'room','actor');assert.equal(room.state_version,2);assert.equal(current.turn,null);
});
test('another actor occupancy is a valid busy state with no details',()=>{
  const v=value();v.current.busy=true;assert.equal(validatePlayView(v,'room','actor')[1].turn,null);
});
test('reject extra private fields and another room',()=>{
  for(const mutate of [v=>v.private_prompt='PRIVATE',v=>v.session.session_id='other',v=>v.current.command='PRIVATE']){
    const v=value();mutate(v);assert.throws(()=>validatePlayView(v,'room','actor'));
  }
});
test('reject another character and a turn ahead of the locked room snapshot',()=>{
  const v=value();v.current={busy:true,turn:turn()};assert.doesNotThrow(()=>validatePlayView(v,'room','actor'));
  v.current.turn.character_id='other';assert.throws(()=>validatePlayView(v,'room','actor'));
  v.current.turn=turn();v.current.turn.result_state_version=3;assert.throws(()=>validatePlayView(v,'room','actor'));
});
test('a nonbusy view cannot carry a private active turn',()=>{
  const v=value();v.current.turn=turn();assert.throws(()=>validatePlayView(v,'room','actor'));
});
const entry=()=>({schema_version:'entry-view-2',session:value().session,case_status:{status:'open'},controls:[{session_id:'room',character_id:'actor',controller_user_id:'user'}],
  members:[{session_id:'room',user_id:'user',role:'player',active:true}],opening:{session_id:'room',initialized:false,current_state_version:2,initial_state_version:null}});
test('entry view preserves uninitialized state and own controls at one room version',()=>{
  const [room,controls,members,opening]=validateEntryView(entry(),'room','user');
  assert.equal(room.state_version,2);assert.equal(controls[0].character_id,'actor');assert.equal(opening.initialized,false);
});
test('entry rejects other controllers, inactive members and mixed opening versions',()=>{
  for(const mutate of [v=>v.controls[0].controller_user_id='other',v=>v.members[0].active=false,v=>v.opening.current_state_version=3,v=>v.opening.session_id='other']){
    const v=entry();mutate(v);assert.throws(()=>validateEntryView(v,'room','user'));
  }
});
test('entry rejects hidden material and duplicate actor identities',()=>{
  const v=entry();v.private_notes='PRIVATE';assert.throws(()=>validateEntryView(v,'room','user'));delete v.private_notes;
  v.controls.push(v.controls[0]);assert.throws(()=>validateEntryView(v,'room','user'));
});
