import test from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import { AuthoringSession } from '../../src_test/front/runtime/authoring-session.mjs';
import { AuthoringApi, draftDetail, copy } from '../../src_test/front/runtime/authoring-api.mjs';
import { PageError } from '../../src_test/front/runtime/api.mjs';
import { exactExcerpt, dependentItems, packageSections, packageEntries, definitionFields, newItem, addPackageItem, removePackageItem, validatePackage } from '../../src_test/front/runtime/authoring-editor.mjs';
if(!globalThis.crypto)globalThis.crypto=webcrypto;
const hash='1'.repeat(64);
function fixture(){
  const p={schema_version:'1.0',scenario_id:'protocol',version:'test-1',title:'协议样例',package_kind:'synthetic_fixture',status:'draft',
    background:'PRIVATE_BACKGROUND',sources:[{id:'source',path:'original.txt',kind:'synthetic'}],excerpts:[{id:'quote',document_id:'source',locator:'0:5',text:'明确的原文'}],
    entities:[],phases:[{id:'phase',title:'调查',goal:'了解情况',completion_guidance:'根据实际事实判断',free_investigation:'自由调查',source_refs:['quote']}],events:[],constraints:[],keeper_notes:[]};
  const detail={view:{draft_id:'draft-one',scenario_id:'protocol',version:'test-1',title:p.title,state_version:0,revision:0,content_hash:hash,status:'draft',confirmation_id:null,release_id:null},
    material:{draft:{package:p,review_issues:[],source_hashes:{source:hash},analysis_notes:[],human_confirmed:false},
      sources:[{document:p.sources[0],text:'明确的原文和其他内容',text_sha256:hash,file_sha256:hash}]},confirmation:null};
  const f={detail,requests:[],receipts:new Map(),writes:0,clearCount:0};
  f.api={clear(){f.clearCount++;},login:async()=>({user_id:'owner'}),drafts:async()=>[copy(f.detail.view)],preparations:async()=>[],releases:async()=>[],
    detail:async()=>{if(f.readFailure){f.readFailure=false;throw new PageError('page_network_interrupted');}return copy(f.detail);},
    draftPath:id=>'/scenario-drafts/'+encodeURIComponent(id),request:async()=>null,
    revisions:async()=>[{revision:0,content_hash:hash,created_at:0}],confirmations:async()=>[],
    revision:async(id,revision)=>({draft_id:id,revision,content_hash:hash,material:copy(detail.material)}),
    write:async(path,method,body)=>{
      f.requests.push(copy({path,method,body}));
      if(f.reject)throw new PageError('access_conflict',409);
      if(f.denied)throw new PageError('access_denied',403);
      if(f.receipts.has(body.request_id))return copy(f.receipts.get(body.request_id));
      f.writes++;const d=f.detail;d.view.state_version++;
      if(method==='PUT'){d.material.draft.package=copy(body.package);d.view.title=body.package.title;d.view.revision++;d.view.confirmation_id=null;d.view.status='draft';d.confirmation=null;}
      if(path.endsWith('/confirm')){d.view.status='confirmed';d.view.confirmation_id='confirmation-one';d.confirmation={confirmation_id:'confirmation-one',scope:body.scope};}
      if(path.endsWith('/publish')){d.view.status='published';d.view.release_id='release-one';}
      if(path.endsWith('/fork') || body.source_kind==='release'){d.view.draft_id='draft-new';d.view.status='draft';d.view.version=body.new_version;d.material.draft.package.version=body.new_version;d.view.confirmation_id=null;d.view.release_id=null;d.confirmation=null;}
      f.receipts.set(body.request_id,copy(d.view));
      if(f.afterWrite)f.afterWrite();
      if(f.lost){f.lost=false;throw new PageError('page_network_interrupted');}
      return copy(d.view);
    }};
  let ids=0;f.session=new AuthoringSession({apiFactory:()=>f.api,newId:()=> 'request-'+(++ids)});return f;
}
async function opened(){const f=fixture();await f.session.login('http://test.invalid','owner','test');await f.session.open('draft-one');return f;}

function sceneFixture(){
  const f=fixture(),p=f.detail.material.draft.package;
  p.schema_version='2.0';delete p.phases;
  p.entities=[{id:'loc_a',kind:'location',name:'甲地',description:'原文地点',source_refs:['quote']},{id:'loc_b',kind:'location',name:'乙地',description:'原文地点',source_refs:['quote']}];
  p.materials={body:{title:'完整正文',description:'完整原文',refs:['quote'],map_text:null}};
  p.scenes={loc_a:{title:'甲地',first:['body'],directory:[],entry_condition:'无条件进入',exit_condition:'无条件离开'},loc_b:{title:'乙地',first:['body'],directory:[],entry_condition:'需许可',exit_condition:'无条件离开'}};
  p.connections=[{origin:'loc_a',destination:'loc_b',travel_requirement:'道路可通行',source_refs:['quote']}];
  return f;
}
test('scene packages retain full material maps and both conditions through save and historical restore',async()=>{
  const f=sceneFixture();draftDetail(f.detail,'draft-one');
  await f.session.login('http://test.invalid','owner','test');await f.session.open('draft-one');
  f.session.edit(p=>p.scenes.loc_b.exit_condition='需获准离开');await f.session.save();
  assert.equal(f.requests[0].body.package.scenes.loc_b.exit_condition,'需获准离开');
  assert.equal(f.requests[0].body.package.phases,undefined);
  assert.equal(f.session.state.editor.materials.body.refs[0],'quote');
  await f.session.history();await f.session.inspectRevision(0);f.session.restoreHistorical();
  assert.equal(f.session.state.editor.scenes.loc_b.entry_condition,'需许可');
});
test('scene editor sections and map operations do not manufacture phase fields',()=>{
  const p=sceneFixture().detail.material.draft.package;
  assert.ok(packageSections(p).some(v=>v[0]==='connections'));
  assert.ok(!packageSections(p).some(v=>v[0]==='phases'));
  assert.ok(!definitionFields(p,'events').some(v=>v[0]==='phase_id'));
  assert.equal(newItem('events',p,()=> 'x').phase_id,undefined);
  assert.equal(validatePackage(p),null);
  p.scenes.loc_b.exit_condition='';assert.match(validatePackage(p),/离开条件/);
  const item=newItem('materials',p,()=> 'new');addPackageItem(p,'materials',item);
  assert.ok(packageEntries(p,'materials').some(e=>e.id===item.id));removePackageItem(p,'materials',item.id);
  assert.ok(!p.materials[item.id]);assert.deepEqual(dependentItems(p,'materials','body'),['甲地','乙地']);
  p.connections.push({...p.connections[0],origin:'loc_b',destination:'loc_a'});
  removePackageItem(p,'connections','0');assert.equal(p.connections[0].origin,'loc_b');
});
test('native transport rejects missing conditions and an accidental phase array',()=>{
  const f=sceneFixture(),p=f.detail.material.draft.package;
  delete p.scenes.loc_a.exit_condition;assert.throws(()=>draftDetail(f.detail,'draft-one'));
  p.scenes.loc_a.exit_condition='无条件离开';p.phases=[];assert.throws(()=>draftDetail(f.detail,'draft-one'));
});

test('detail cannot silently bind another draft or lifecycle',()=>{
  const f=fixture();assert.throws(()=>draftDetail(f.detail,'someone-else'));
  f.detail.view.status='confirmed';assert.throws(()=>draftDetail(f.detail,'draft-one'));
});
test('lost write uses exactly the same ID and body, settles only once',async()=>{
  const f=await opened(),s=f.session;s.edit(p=>p.title='修改');f.lost=true;await s.save();
  assert.equal(s.state.pending.kind,'save');assert.equal(f.writes,1);assert.throws(()=>s.edit(p=>p.title='错误后续'));
  assert.throws(()=>s.prepareReview());await s.retry();assert.deepEqual(f.requests[0],f.requests[1]);
  assert.equal(f.writes,1);assert.equal(s.state.pending,null);assert.equal(s.state.editor.title,'修改');
});
test('known write followed by failed read retries GET without another POST',async()=>{
  const f=await opened(),s=f.session;s.edit(p=>p.title='已提交');f.afterWrite=()=>{f.readFailure=true;};await s.save();
  assert.ok(s.state.pending.receipt);await s.retry();assert.equal(f.requests.length,1);assert.equal(s.state.pending,null);
});
test('review captures saved version; editing invalidates it; no automatic confirmation or publication',async()=>{
  const f=await opened(),s=f.session;s.prepareReview();assert.equal(f.writes,0);s.edit(p=>p.title='更新');
  assert.equal(s.state.review,null);await assert.rejects(s.confirm('slice','test'));assert.equal(f.writes,0);
  await s.save();s.prepareReview();const target=copy(s.state.review);await s.confirm('slice','Explicit test action');
  assert.equal(f.requests.at(-1).body.expected_state_version,target.expected_state_version);
  assert.equal(f.requests.at(-1).body.expected_content_hash,target.expected_content_hash);
  assert.equal(f.requests.at(-1).body.draft_id,undefined);assert.equal(s.state.detail.view.status,'confirmed');
  assert.equal(f.requests.some(r=>r.path.endsWith('/publish')),false);await s.publish();assert.equal(s.state.detail.view.status,'published');
});
test('stale version preserves local changes and needs an explicit load to discard',async()=>{
  const f=await opened(),s=f.session;s.edit(p=>p.title='本地修改');f.detail.view.state_version=2;f.detail.view.title='服务器更新';f.detail.material.draft.package.title='服务器更新';f.reject=true;
  await s.save();assert.equal(s.state.conflict,true);assert.equal(s.state.editor.title,'本地修改');assert.equal(s.state.pending,null);
  await s.compareRemote();assert.equal(s.state.editor.title,'本地修改');s.loadRemote();assert.equal(s.state.editor.title,'服务器更新');assert.equal(s.state.dirty,false);
});
test('late private response after logout cannot repopulate the next account',async()=>{
  const f=await opened(),s=f.session;let finish;f.api.detail=()=>new Promise(resolve=>finish=resolve);
  const loading=s.open('draft-one');s.clear();finish(copy(f.detail));await loading;
  assert.equal(s.state.detail,null);assert.equal(s.state.identity,null);assert.equal(JSON.stringify(s.state).includes('PRIVATE_BACKGROUND'),false);
});
test('lost confirmation cannot be rebound to an edited or newly loaded version',async()=>{
  const f=await opened(),s=f.session;s.prepareReview();f.lost=true;await s.confirm('slice','test');
  await assert.rejects(s.open('draft-one'));assert.throws(()=>s.edit(p=>p.background='later'));
  await s.retry();assert.equal(f.writes,1);assert.equal(s.state.detail.view.status,'confirmed');
});
test('permission failure clears draft, private history and pending request',async()=>{
  const f=await opened(),s=f.session;s.edit(p=>p.title='secret');f.denied=true;await s.save();
  assert.equal(s.state.identity,null);assert.equal(s.state.pending,null);assert.equal(s.state.editor,null);
});
test('new version is a distinct unconfirmed draft and does not submit approval JSON',async()=>{
  const f=await opened(),s=f.session;await s.fork('test-2');assert.equal(s.state.detail.view.draft_id,'draft-new');
  assert.equal(s.state.detail.view.confirmation_id,null);assert.equal(f.requests[0].body.new_version,'test-2');
  assert.equal(f.requests[0].body.human_confirmed,undefined);
});
test('historical inspection does not replace the current editor; restore is unsaved',async()=>{
  const f=await opened(),s=f.session;await s.history();await s.inspectRevision(0);assert.equal(s.state.dirty,false);
  s.restoreHistorical();assert.equal(s.state.dirty,true);assert.equal(f.writes,0);assert.equal(s.state.review,null);
});
test('explicitly discarding local edits permits a separate release derivation without saving them',async()=>{
  const f=await opened(),s=f.session;s.edit(p=>p.title='不要保存的本地修改');
  await assert.rejects(s.deriveRelease({release_id:'release-original'},'test-new'));
  s.discardEdits();assert.equal(s.state.dirty,false);assert.equal(s.state.editor.title,'协议样例');
  await s.deriveRelease({release_id:'release-original'},'test-new');
  assert.equal(f.requests.length,1);assert.equal(f.requests[0].body.source_kind,'release');
  assert.equal(f.requests[0].body.package,undefined);
});
test('exact selections retain literal text, do not create duplicate quotes and track dependencies',()=>{
  const f=fixture(),p=f.detail.material.draft.package,source=f.detail.material.sources[0];
  const existing=exactExcerpt(p,source,0,5,()=> 'id');assert.equal(existing.id,'quote');
  const added=exactExcerpt(p,source,5,source.text.length,()=> 'abcdef');assert.equal(added.text,'和其他内容');
  assert.equal(exactExcerpt(p,source,1,1,()=> 'id'),null);assert.deepEqual(dependentItems(p,'excerpts','quote'),['调查']);
});
test('transport keeps secrets out of URLs and rejects response error prose',async()=>{
  const requests=[];const api=new AuthoringApi('http://test.invalid',async(url,options)=>{
    requests.push({url,options});return new Response(JSON.stringify({error:'PRIVATE_REJECTED_BODY'}),{status:503,headers:{'Content-Type':'application/json'}});
  });api.token='test-only-token';await assert.rejects(api.detail('draft/one'),error=>error.code==='page_request_failed' && !error.message.includes('PRIVATE'));
  assert.equal(requests[0].url,'http://test.invalid/runtime/scenario-drafts/draft%2Fone');
  assert.equal(requests[0].options.credentials,'omit');assert.equal(requests[0].options.redirect,'error');assert.equal(requests[0].options.cache,'no-store');
});
