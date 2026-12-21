import test from 'node:test';
import assert from 'node:assert/strict';
import { ActionLog, actionPage, ConversationSession } from '../../src_test/front/runtime/conversation-session.mjs';
import { conversationEntries } from '../../src_test/front/runtime/conversation-view.mjs';

const action=(id,version,text='我先观察。')=>({turn_id:'turn-'+id,command_id:id,character_id:'actor',name:'林远',text,
  base_state_version:version,submitted_at:'2026-11-19T10:00:0'+version+'.000000'});
const page=()=>({schema_version:'player-actions-1',session_id:'room',items:[action('a',1)],next_offset:1,has_more:false});
const keeper=(turn,version)=>({message_id:'message-'+turn,payload:{turn_id:'turn-'+turn,state_version:version,text:'守秘人的回应。'}});
const state=()=>({story:{items:new Map()},actions:new ActionLog()});

test('own action page rejects hidden fields, wrong scope and invalid cursors',()=>{
  assert.equal(actionPage(page(),'room',0).items[0].name,'林远');
  for(const change of [p=>p.session_id='other',p=>p.items[0].private_payload='PRIVATE',p=>p.next_offset=5,
    p=>p.items[0].submitted_at='invalid',p=>p.items.push(p.items[0])]){
    const p=page();change(p);assert.throws(()=>actionPage(p,'room',0));
  }
});
test('saved action replay deduplicates and permits a current display-name update',()=>{
  const log=new ActionLog();log.merge([action('a',1)]);log.merge([action('a',1)]);
  assert.equal(log.items.size,1);log.merge([{...action('a',1),name:'新名字'}]);
  assert.equal(log.items.get('a').name,'新名字');
  assert.throws(()=>log.merge([action('a',1,'changed')]));
});
test('actions appear before their own reply even for a reply without a state increment',()=>{
  const s=state();s.story.items.set('m1',keeper('a',1));s.story.items.set('m2',keeper('b',2));
  s.actions.merge([action('b',1),action('a',0)]);
  assert.deepEqual(conversationEntries(s).map(e=>e.key),['player:a','keeper:message-a','player:b','keeper:message-b']);
});
test('a cancelled turn without narration stays between earlier and later turns',()=>{
  const s=state();s.story.items.set('m1',keeper('a',1));s.story.items.set('m2',keeper('c',2));
  s.actions.merge([action('a',0),action('b',1),{...action('c',1),submitted_at:'2026-11-19T10:00:02.000000'}]);
  assert.deepEqual(conversationEntries(s).map(e=>e.key),['player:a','keeper:message-a','player:b','player:c','keeper:message-c']);
});
test('outgoing uncertain input is visibly provisional and server history replaces it once',()=>{
  const s=state();s.outgoing={...action('a',1),status:'uncertain'};
  assert.equal(conversationEntries(s)[0].status,'uncertain');
  s.actions.merge([action('a',1)]);
  assert.equal(conversationEntries(s).length,1);assert.equal(conversationEntries(s)[0].status,'accepted');
});
test('player markup remains a text value for safe rendering',()=>{
  const s=state();s.actions.merge([action('a',1,'<img src=x onerror=alert(1)>')]);
  assert.equal(conversationEntries(s)[0].text,'<img src=x onerror=alert(1)>');
});

test('a lost reply preserves provisional text and a changed retry cannot replace it',async()=>{
  const session=new ConversationSession({watch:false});
  session.state={...session.state,phase:'room',identity:{user_id:'user'},room:{session_id:'room',state_version:1},
    initialized:true,character:'actor',connection:'live',actions:new ActionLog()};
  session.roomAbort=new AbortController();session.saved={character:'actor',turn:null,command:null,reply:null};
  session.meta={save:value=>value};session.api={server:'http://test.invalid',
    submit:async()=>{throw Object.assign(Error('lost'),{code:'page_network_interrupted'});}};
  await assert.rejects(session.send('我查看门锁。'));
  assert.equal(session.state.outgoing.text,'我查看门锁。');
  assert.equal(session.state.outgoing.status,'uncertain');
  assert.equal(session.state.uncertain,true);
  await assert.rejects(session.send('改写原请求'),/page_retry_changed/);
  assert.equal(session.state.outgoing.text,'我查看门锁。');
});

test('a confirmed server rejection is labelled unsent rather than accepted',async()=>{
  const session=new ConversationSession({watch:false});
  session.state={...session.state,phase:'room',identity:{user_id:'user'},room:{session_id:'room',state_version:1},
    initialized:true,character:'actor',connection:'live',actions:new ActionLog()};
  session.roomAbort=new AbortController();session.saved={character:'actor',turn:null,command:null,reply:null};
  session.meta={save:value=>value};session.api={server:'http://test.invalid',command:async()=>null,
    submit:async()=>{throw Object.assign(Error('rejected'),{code:'access_conflict',status:409});}};
  await assert.rejects(session.send('这次行动未被接收。'));
  assert.equal(session.state.outgoing.status,'failed');
  assert.equal(session.state.uncertain,false);
  assert.equal(session.state.actions.items.size,0);
});

test('battle ending precedes automatic continuation without a synthetic player action',()=>{
  const s=state();s.character='actor';s.actions.merge([action('a',1)]);
  s.story.items.set('post',keeper('post',4));
  s.story.combat={character:'actor',rows:[{turn_id:'turn-a',post_turn:'turn-post',name:'林远',
    history:[{role:'player',text:'我停手。'},{role:'keeper',text:'守卫投降。'}]}]};
  const keys=()=>conversationEntries(s).map(e=>e.key);
  const after=['combat:turn-post:0','combat:turn-post:1','keeper:message-post'];
  assert.deepEqual(keys(),['player:a',...after]);
  s.story.items.set('a',keeper('a',2));
  assert.deepEqual(keys(),['player:a','keeper:message-a',...after]);
  assert.deepEqual(conversationEntries(s).slice(-3).map(e=>e.role),['player','keeper','keeper']);
  s.character='other';
  assert.deepEqual(keys(),['player:a','keeper:message-a','keeper:message-post']);
});
