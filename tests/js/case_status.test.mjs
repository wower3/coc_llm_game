import test from 'node:test';
import assert from 'node:assert/strict';
import { validateCaseStatus, renderCaseCompletion } from '../../src_test/front/runtime/case-status.mjs';
import { validatePlayView } from '../../src_test/front/runtime/play-view.mjs';
import { validateEntryView } from '../../src_test/front/runtime/entry-view.mjs';

test('only a minimal server lifecycle is accepted, never a proposed ending or private material',()=>{
  for(const status of ['open','closing','closed'])assert.deepEqual(validateCaseStatus({status}),{status});
  for(const value of [null,{},true,{status:'ended'},{status:'closed',ending:'PRIVATE'},
    {status:'closed',turn_id:'other-private-turn'},{status:'open',ending_flag:1}])
    assert.throws(()=>validateCaseStatus(value),/page_protocol_invalid/);
});

test('play and entry views require a supported authoritative case status',()=>{
  const session={session_id:'room',scenario_id:'test',scenario_version:'1',rules_version:'test',state_version:2};
  const play={schema_version:'play-view-2',session,current:{busy:false,turn:null},case_status:{status:'closing'}};
  assert.equal(validatePlayView(play,'room','actor')[2].status,'closing');
  assert.throws(()=>validatePlayView({...play,case_status:undefined},'room','actor'));
  assert.throws(()=>validatePlayView({...play,schema_version:'play-view-1'},'room','actor'));
  const entry={schema_version:'entry-view-2',session,controls:[],members:[],
    opening:{session_id:'room',initialized:true,current_state_version:2,initial_state_version:1},case_status:{status:'closed'}};
  assert.equal(validateEntryView(entry,'room','user')[4].status,'closed');
  assert.throws(()=>validateEntryView({...entry,case_status:{status:'guessed'}},'room','user'));
});

test('completion announcement distinguishes delivery from closure and clears when leaving the room',()=>{
  const nodes=new Map(); let writes=0;
  for(const key of ['[data-case-title]','[data-case-description]']) {
    let content=''; nodes.set(key,{get textContent(){return content;},set textContent(value){writes++;content=value;}});
  }
  const panel={hidden:true,querySelector:selector=>nodes.get(selector)};
  const state={phase:'room',caseStatus:{status:'closing'}};
  renderCaseCompletion(panel,state); assert.equal(panel.hidden,false);
  assert.match(nodes.get('[data-case-title]').textContent,/收尾/);
  assert.match(nodes.get('[data-case-description]').textContent,/继续送达/);
  const previous=writes;renderCaseCompletion(panel,state);assert.equal(writes,previous,'polling must not repeat live announcements');
  state.caseStatus.status='closed';renderCaseCompletion(panel,state);
  assert.match(nodes.get('[data-case-title]').textContent,/已结案/);
  state.phase='lobby';renderCaseCompletion(panel,state);assert.equal(panel.hidden,true);
  assert.equal(nodes.get('[data-case-title]').textContent,'');
  state.phase='room';state.caseStatus={status:'open'};renderCaseCompletion(panel,state);assert.equal(panel.hidden,true);
});
