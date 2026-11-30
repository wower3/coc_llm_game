import test from 'node:test';
import assert from 'node:assert/strict';
import { readHistory } from '../../src_test/front/runtime/history-view.mjs';
import { HistoryFeedClient } from '../../src_test/front/runtime/history-client.mjs';
import { webcrypto } from 'node:crypto';
globalThis.crypto??=webcrypto;

const message=()=>({message_id:'message',event:'narration',payload:{schema_version:'narration-message-1',turn_id:'turn',state_version:2,text:'已批准的叙述'}});
const page=()=>({schema_version:'history-page-1',session_id:'room',state_version:2,items:[message()],cursor:'message',has_more:false});
const api=value=>({roomPath:room=>'/sessions/'+room,request:async()=>value});
test('history reads carry no delivery token and preserve original identity',async()=>{
  const calls=[],service=api(page());service.request=async(path,options)=>{calls.push([path,options]);return page();};
  const result=await readHistory(service,'room',null,new AbortController().signal);
  assert.equal(result.items[0].message_id,'message');assert.ok(calls[0][0].startsWith('/sessions/room/history?'));
  assert.deepEqual(Object.keys(calls[0][1]),['signal']);
});
test('reject token injection, duplicate IDs, inconsistent cursors and private fields',async()=>{
  for(const mutate of [v=>v.items[0].receipt_token='secret',v=>v.items.push(message()),v=>v.cursor='wrong',v=>v.private_notes='secret',v=>v.session_id='other',v=>v.state_version=1]){
    const value=page();mutate(value);await assert.rejects(readHistory(api(value),'room',null));
  }
});
test('empty history preserves cursor and cannot claim more without progress',async()=>{
  const value={schema_version:'history-page-1',session_id:'room',state_version:2,items:[],cursor:'previous',has_more:false};
  assert.equal((await readHistory(api(value),'room','previous')).cursor,'previous');
  value.has_more=true;await assert.rejects(readHistory(api(value),'room','previous'));
});

function feedFetch({denyOffer=false,changeOffer=false}={}){
  const state={consumed:0,offers:0,acks:0,acknowledged:false};
  state.fetch=async(input,options={})=>{
    const path=new URL(input).pathname;
    const response=(body,status=200)=>new Response(JSON.stringify(body),{status,headers:{'content-type':'application/json'}});
    if(path.endsWith('/auth/me'))return response({user_id:'user'});
    if(path==='/runtime/sessions/room')return response({session_id:'room',scenario_id:'test',scenario_version:'1',rules_version:'test',state_version:2});
    if(path.endsWith('/history'))return response(page());
    if(path.endsWith('/offer')){
      assert.equal(options.method,'POST');state.offers++;
      if(denyOffer)return response({error:'access_denied'},403);
      const item={...message(),reception:state.acknowledged?'acknowledged':'awaiting_ack',receipt_token:state.acknowledged?null:'x'.repeat(48)};
      if(changeOffer)item.payload={...item.payload,text:'unbound replacement'};
      return response(item);
    }
    if(path.endsWith('/ack')){
      state.acks++;state.acknowledged=true;
      return response({error:'service_unavailable'},503);
    }
    throw Error('unexpected route');
  };
  return state;
}
test('ACK success-response loss replays the same identity without consuming twice',async()=>{
  const state=feedFetch();
  const client=new HistoryFeedClient({server:'http://local.test',sessionId:'room',tokenProvider:()=> 'test-token',
    fetchImpl:state.fetch,consume:async()=>{state.consumed++;},sleep:async()=>{}});
  const result=await client.run({maxRetries:2});
  assert.equal(result.status,'caught_up');assert.equal(state.consumed,1);assert.equal(state.offers,2);assert.equal(state.acks,1);
});
test('fresh offer denial prevents consumption even after a valid history read',async()=>{
  const state=feedFetch({denyOffer:true});
  const client=new HistoryFeedClient({server:'http://local.test',sessionId:'room',tokenProvider:()=> 'test-token',
    fetchImpl:state.fetch,consume:async()=>{state.consumed++;}});
  await assert.rejects(client.run(),error=>error.code==='feed_access_denied');assert.equal(state.consumed,0);assert.equal(state.acks,0);
});
test('an offer cannot substitute another payload for a historical message ID',async()=>{
  const state=feedFetch({changeOffer:true});
  const client=new HistoryFeedClient({server:'http://local.test',sessionId:'room',tokenProvider:()=> 'test-token',
    fetchImpl:state.fetch,consume:async()=>{state.consumed++;}});
  await assert.rejects(client.run(),error=>error.code==='feed_protocol_invalid');assert.equal(state.consumed,0);assert.equal(state.acks,0);
});
