import test from 'node:test';
import assert from 'node:assert/strict';
import { ReadRetryApi } from '../../src_test/front/runtime/read-retry-api.mjs';

const makeApi=(...args)=>{const api=new ReadRetryApi(...args);api.token='test-token';return api;};
const unavailable=status=>new Response(JSON.stringify({error:'service_unavailable'}),{status});
test('safe GET creates at most three fresh requests with bounded backoff',async()=>{
  let calls=0;const waits=[];
  const api=makeApi('http://local.test',async()=>++calls<3?unavailable(503):new Response('{}',{headers:{'content-type':'application/json'}}),async milliseconds=>waits.push(milliseconds));
  await api.request('/sessions/room/characters/actor/play-view');
  assert.equal(calls,3);assert.deepEqual(waits,[250,500]);
});
test('mutation and legacy delivery routes are never replayed',async()=>{
  for(const [path,method] of [['/sessions/room/characters/actor/commands','POST'],['/sessions/room/turns/turn/confirmations','POST'],
    ['/sessions/room/feed/message/ack','POST'],['/sessions/room/feed/message/offer','POST'],['/sessions/room/feed','GET'],['/sessions/room/events','GET']]){
    let calls=0;const api=makeApi('http://local.test',async()=>{calls++;return unavailable(503);},async()=>assert.fail('must not back off'));
    await assert.rejects(api.request(path,{method}));assert.equal(calls,1);
  }
});
test('authorization and version denials are terminal even with a conflicting error code',async()=>{
  for(const status of [401,403,409,422]){
    let calls=0;const api=makeApi('http://local.test',async()=>{calls++;return unavailable(status);},async()=>assert.fail('must not retry'));
    await assert.rejects(api.request('/sessions/room/history'));assert.equal(calls,1);
  }
});
test('exhaustion returns the actual error and invalid success bodies are not retried',async()=>{
  let calls=0;const api=makeApi('http://local.test',async()=>{calls++;return unavailable(503);},async()=>{});
  await assert.rejects(api.request('/sessions/room/turns/turn'),error=>error.code==='service_unavailable');assert.equal(calls,3);
  calls=0;const invalid=makeApi('http://local.test',async()=>{calls++;return new Response('{');},async()=>assert.fail('must not retry invalid success'));
  await assert.rejects(invalid.request('/auth/me'));assert.equal(calls,1);
});
test('abort during recovery stops pending waits and future requests',async()=>{
  const controller=new AbortController();let calls=0;
  const api=makeApi('http://local.test',async()=>{calls++;return unavailable(503);});
  const pending=assert.rejects(api.request('/sessions/room/entry-view',{signal:controller.signal}),error=>error.code==='page_cancelled');
  await new Promise(resolve=>setTimeout(resolve,0));controller.abort();
  await pending;assert.equal(calls,1);
});
