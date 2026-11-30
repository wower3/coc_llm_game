import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { EffectsSession } from "../../src_test/front/runtime/effects-session.mjs";
import { HistoryFeedClient } from "../../src_test/front/runtime/history-client.mjs";
import { canAct } from "../../src_test/front/runtime/page-session.mjs?rev=d003-2";
if(!globalThis.crypto)globalThis.crypto=webcrypto;
let input="";for await(const chunk of process.stdin)input+=chunk;const config=JSON.parse(input);
const data=new Map(config.metadata||[]),storage={getItem:k=>data.get(k)??null,setItem:(k,v)=>data.set(k,v)};
const locks={request:async(_key,_options,run)=>run({})};
let stage='login';const requests=[];
const categories=new Set(['login','me','entry-view','play-view','history','dossier','feed','events','commands','confirmations','ack','offer']);
const fetchImpl=async(input,options)=>{
  const suffix=new URL(input).pathname.split('/').at(-1),category=categories.has(suffix)?suffix:'other',started=performance.now();
  let status=0;
  try{const response=await globalThis.fetch(input,options);status=response.status;return response;}
  finally{if(requests.length===40)requests.shift();requests.push({category,status,seconds:Number(((performance.now()-started)/1000).toFixed(3))});}
};
let feedCaughtUp=false,feedGeneration=0;
const feedFactory=options=>{
  const generation=++feedGeneration;feedCaughtUp=false;
  const feed=new HistoryFeedClient(options),batch=feed.batch.bind(feed);
  feed.batch=async(...args)=>{const more=await batch(...args);if(!more&&generation===feedGeneration)feedCaughtUp=true;return more;};
  return feed;
};
const app=new EffectsSession({storage,locks,fetchImpl,feedFactory,pollMs:config.poll_ms||150,maxPolls:200});
const until=async(predicate)=>{const deadline=Date.now()+(config.timeout_ms||18000);while(!(await predicate())){if(app.state.connection==='stopped'||app.state.turn?.processing.needs_attention)throw Error('client stopped: '+app.state.error);if(Date.now()>deadline)throw Error("condition timeout: "+app.state.error+" "+JSON.stringify(app.state.turn?.processing));await new Promise(r=>setTimeout(r,25));}};
try{
  await app.login({server:config.server,login:config.login,password:config.password});stage='enter';await app.enter(config.room);
  if(config.action==='play'){
    stage='ready';await until(()=>canAct(app.state));
    await until(()=>feedCaughtUp&&canAct(app.state));
    stage='command';assert.equal(await app.attempt(()=>app.send('先询问，再查看门房。')),false);
    assert.equal(app.state.error,'service_unavailable');
    assert.equal(app.state.uncertain,true);
    stage='command_recovery';await app.enter(config.room);await until(()=>app.state.connection==='live');
    if(config.async_executor)await until(()=>app.state.turn?.pending);
    assert.ok(app.state.turn.pending);
    const request=app.state.turn.pending.request_id;
    stage='confirmation';assert.equal(await app.attempt(()=>app.respond('confirm')),false);
    assert.equal(app.state.error,'service_unavailable');assert.equal(app.state.reply.request_id,request);
    stage='confirmation_recovery';await app.enter(config.room);
    stage='publication';await until(()=>app.state.turn?.processing.publication==='succeeded');
    await app.fxChain;
    assert.equal(app.state.turn.pending,null);assert.equal(app.state.dossier.data.sheet.vitals.sanity,config.expected_sanity);
    assert.ok([...app.state.presentations.values()].some(p=>p.data.effects.some(e=>e.kind==='dice'&&e.value===100&&e.loss===2)));
    if(!config.async_executor)assert.ok([...app.state.presentations.values()].every(p=>p.live===false));
    assert.equal(request.length>0,true);
  }else{
    await until(()=>app.state.connection==='live');await app.fxChain;
    assert.equal(app.state.dossier.data.sheet.vitals.sanity,config.expected_sanity);
    assert.ok([...app.state.presentations.values()].every(p=>p.live===false));
  }
  const result={phase:app.state.phase,sanity:app.state.dossier.data.sheet.vitals.sanity,
    story_items:app.state.story.items.size,knowledge_items:app.state.dossier.data.knowledge.items.length,
    dice_effects:[...app.state.presentations.values()].flatMap(p=>p.data.effects).filter(e=>e.kind==='dice').length,
    live_effect_groups:[...app.state.presentations.values()].filter(p=>p.live).length,metadata:[...data]};
  const raw=JSON.stringify(result.metadata);assert.ok(!raw.includes(config.password));assert.ok(!raw.includes('理智只扣除一次'));assert.ok(!raw.includes('access_token'));
  process.stdout.write(JSON.stringify(result));
}catch(error){
  process.stderr.write('D006_DIAGNOSTIC '+JSON.stringify({stage,error_type:error.name,code:error.code||null,
    page_error:app.state.error||null,connection:app.state.connection,processing:app.state.turn?.processing||null,requests})+'\n');
  throw error;
}finally{app.clear();await Promise.allSettled([app.feedTask,app.pollTask]);}
