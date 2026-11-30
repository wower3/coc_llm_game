import test from "node:test";
import assert from "node:assert/strict";
import { EffectQueue, validatePresentation, loadPreferences, savePreferences } from "../../src_test/front/runtime/effects.mjs";
const effect=(id="fx-1")=>({kind:"dice",effect_id:id,check_id:"check-1",check_kind:"sanity",value:100,level:"fumble",loss:2});
const scope={room:"r",character:"c",message:{message_id:"m",payload:{turn_id:"t",state_version:3}}};
const view=()=>({schema_version:"presentation-1",session_id:"r",character_id:"c",message_id:"m",turn_id:"t",state_version:3,effects:[effect()]});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
test("exact saved values survive validation without a client roll",()=>{
  const value=validatePresentation(view(),scope);assert.equal(value.effects[0].value,100);assert.equal(value.effects[0].loss,2);
});
test("reject mismatched identity and hidden payload fields",()=>{
  for(const mutate of [v=>v.session_id="other",v=>v.character_id="other",v=>v.state_version=4,v=>v.message_id="other",v=>v.effects[0].hidden=false]){
    const value=view();mutate(value);assert.throws(()=>validatePresentation(value,scope));
  }
});
test("scene IDs must be in local whitelist; URLs never enter the view",()=>{
  const value=view();value.effects=[{kind:"scene",effect_id:"scene-1",resource_id:"https://bad.invalid"}];
  assert.throws(()=>validatePresentation(value,scope));value.effects[0].resource_id="archive-night";assert.doesNotThrow(()=>validatePresentation(value,scope));
});
test("duplicate and excessive effects fail rather than replay",()=>{
  const value=view();value.effects.push(effect());assert.throws(()=>validatePresentation(value,scope));
  value.effects=Array.from({length:98},(_,i)=>effect("e"+i));assert.throws(()=>validatePresentation(value,scope));
});
test("historical effects restore static cards with no playback",async()=>{
  let played=0,staticCount=0;const q=new EffectQueue({play:async()=>played++,staticEffect:()=>staticCount++});
  q.add(effect());await tick();assert.equal(played,0);assert.equal(staticCount,1);
});
test("same source is one static result and one animation",async()=>{
  let played=0,staticCount=0;const q=new EffectQueue({play:async()=>played++,staticEffect:()=>staticCount++});
  q.add(effect(),{live:true});q.add(effect(),{live:true});await tick();assert.equal(played,1);assert.equal(staticCount,1);
});
test("same source with another result is rejected",()=>{
  const q=new EffectQueue({play:async()=>{}});q.add(effect());assert.throws(()=>q.add({...effect(),value:1}),/presentation_conflict/);
});
test("skip aborts active playback and keeps the static authoritative result",async()=>{
  let aborted=false,staticCount=0;const q=new EffectQueue({staticEffect:()=>staticCount++,play:(_,signal)=>new Promise(resolve=>signal.addEventListener("abort",()=>{aborted=true;resolve();}))});
  q.add(effect(),{live:true});q.add(effect("fx-2"),{live:true});q.skip();await tick();assert.equal(aborted,true);assert.equal(q.pending.length,0);assert.equal(staticCount,2);
});
test("reduced motion suppresses playback while retaining results",async()=>{
  let played=0,staticCount=0;const q=new EffectQueue({play:async()=>played++,staticEffect:()=>staticCount++});q.setReduced(true);q.add(effect(),{live:true});await tick();assert.equal(played,0);assert.equal(staticCount,1);
});
test("queue overflow retains static facts without an unbounded animation backlog",()=>{
  let staticCount=0;const q=new EffectQueue({capacity:2,play:()=>new Promise(()=>{}),staticEffect:()=>staticCount++});
  for(let i=0;i<10;i++)q.add(effect("e"+i),{live:true});assert.equal(q.pending.length,2);assert.equal(staticCount,10);q.clear();
});
test("room reset aborts the old queue and permits scoped identities again",async()=>{
  let played=0;const q=new EffectQueue({play:async()=>played++});q.add(effect(),{live:true});q.clear();q.add(effect(),{live:true});await tick();assert.equal(played,2);assert.equal(q.seen.size,1);
});
test("playback failure cannot block later results",async()=>{
  let played=0,errors=0;const q=new EffectQueue({play:async()=>{if(++played===1)throw Error("optional animation failed");},onError:()=>errors++});
  q.add(effect(),{live:true});q.add(effect("second"),{live:true});await tick();await tick();assert.equal(played,2);assert.equal(errors,1);
});
test("preference storage contains only booleans and defaults to mute",()=>{
  const data=new Map(),storage={getItem:k=>data.get(k)??null,setItem:(k,v)=>data.set(k,v)};
  assert.deepEqual(loadPreferences(storage),{muted:true,reduced:false});savePreferences(storage,{muted:false,reduced:true,prose:"PRIVATE"});
  assert.deepEqual(loadPreferences(storage),{muted:false,reduced:true});assert.ok(!JSON.stringify([...data]).includes("PRIVATE"));
});
test("optional corrupt or unavailable preference storage cannot stop the game",()=>{
  const bad={getItem:()=>'{"token":"PRIVATE"}',setItem:()=>{throw Error("full");}};
  assert.deepEqual(loadPreferences(bad),{muted:true,reduced:false});assert.equal(savePreferences(bad,{muted:true,reduced:false}),false);
});
