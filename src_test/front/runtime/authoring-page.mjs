import { AuthoringSession, statusLabel } from './authoring-session.mjs?rev=case-1';
import { sections, fields, newItem, newRollPlan, dependentItems, validatePackage, exactExcerpt, packageSections, definitionFields, packageEntries, addPackageItem, removePackageItem } from './authoring-editor.mjs';

const $ = id => document.getElementById(id);
const node = (tag,text='',className='') => { const n=document.createElement(tag); n.textContent=text; if(className)n.className=className; return n; };
const button = (text,action,className='quiet-button') => { const n=node('button',text,className); n.type='button'; n.addEventListener('click',act(action)); return n; };
const runError = error => session.fail(error);
const act = fn => async event => { event?.preventDefault(); try { await fn(event); } catch(error) { runError(error); } };
const messages={page_access_lost:'登录或访问权限已失效，请重新登录。',authentication_required:'请先登录。',page_network_interrupted:'连接中断。若操作已送出，请用原请求重试。',
  page_response_incomplete:'响应未完整读取，请用原请求恢复。',service_unavailable:'服务暂时不可用，请稍后重试。',authoring_conflict:'服务器版本已变化，或当前内容不能用于这项操作。本地修改已保留，请对照最新稿。',
  invalid_request:'请检查必填内容、引用关系和关键先后。',authoring_save_first:'请先保存修改，再审核当前稿。',authoring_review_changed:'草稿已改变，请重新审核这份已保存稿。',
  authoring_confirm_first:'请先明确确认当前保存稿。',authoring_readonly:'已发布版本不能直接修改，请创建修订版。',authoring_pending:'上一次操作的结果尚未确认，请先恢复原请求。',
  authoring_unsaved:'还有未保存的修改，请先保存或明确放弃。',authoring_protocol_invalid:'读取的材料不完整，已停止后续操作，请重新读取。'};
let library='drafts',section='overview',selected={},sourceId=null,editorKey='',sourceKey='',deriveTarget=null,publishTarget=null,localMessage=null;
const session=new AuthoringSession({changed:render});
// Derivation can be opened from a released library entry before any draft is selected.
document.querySelector('.author-workspace').insertBefore($('derive-panel'),$('author-empty'));
const editable = s => !!s.detail && s.detail.view.status!=='published' && !s.busy && !s.pending;
const discard = () => !session.state.dirty || window.confirm('当前有未保存的修改。要放弃这些修改并切换吗？');
function choose(id){ if(discard())return session.open(id,{discard:true}); }
function options(select,values,current){select.replaceChildren(); for(const [id,title] of values){const o=node('option',title);o.value=id;select.append(o);}select.value=current ?? '';}
function showMessage(text){localMessage=text;render(session.state);}

function drawLibrary(s){
  for(const b of $('library-tabs').children)b.setAttribute('aria-pressed',String(b.dataset.library===library));
  const query=$('library-search').value.trim().toLocaleLowerCase(); $('library-list').replaceChildren();
  const rows=s[library].filter(r=>(r.title+' '+r.version).toLocaleLowerCase().includes(query));
  if(!rows.length)$('library-list').append(node('p',query?'没有匹配的剧本。':'这里还没有条目。','empty-note'));
  for(const row of rows){
    const card=node('article','','library-card'+(row.draft_id===s.detail?.view.draft_id?' selected':''));
    card.append(node('h3',row.title),node('p',row.version+' · '+(library==='releases'?'已发布':statusLabel(row.status))));
    let action;
    if(library==='drafts')action=button('打开草稿 ↗',()=>choose(row.draft_id));
    if(library==='releases'){
      const published=s.drafts.find(d=>d.release_id===row.release_id);
      if(published){const read=button('查看固定稿',()=>choose(published.draft_id));read.disabled=s.busy || !!s.pending;card.append(read);}
      action=button('创建修订版 ↗',()=>{if(!discard())return;if(s.dirty)session.discardEdits();deriveTarget={release:row};$('derive-version').value='';render(s);$('derive-version').focus();});
    }
    if(library==='preparations'){
      const existing=s.drafts.find(d=>d.scenario_id===row.scenario_id && d.version===row.version);
      action=existing?button('打开已有草稿 ↗',()=>choose(existing.draft_id)):button('加入草稿库 ↗',()=>{if(!discard())return;if(s.dirty)session.discardEdits();return session.importPrepared(row);});
      action.disabled=!existing && row.status!=='awaiting_review';
    }
    action.disabled ||= s.busy || !!s.pending;card.append(action);$('library-list').append(card);
  }
  $('library-more').hidden=library==='releases' || !(library==='drafts'?s.moreDrafts:s.morePreparations);
  $('library-more').disabled=s.busy || !!s.pending;
}

function sourceChoices(container,key,row,p,disabled){
  const choices=node('div','','reference-choices');
  const isSource=['source_refs','refs'].includes(key);
  const values=isSource?p.excerpts:['first','directory'].includes(key)?Object.entries(p.materials || {}).map(([id,row])=>({id,name:row.title})):p.entities;
  if(!values.length)choices.append(node('p',key==='source_refs'?'请从右侧原文选取并加入摘录。':'暂无可关联条目。','field-help'));
  for(const item of values){
    const line=node('div','','reference-row'),label=node('label','','check-label'),input=node('input');input.type='checkbox';input.checked=(row[key] || []).includes(item.id);input.disabled=disabled;
    label.append(input,document.createTextNode(isSource?item.text.slice(0,95)+(item.text.length>95?'…':''):item.name));
    input.addEventListener('change',()=>session.edit(()=>{row[key]=input.checked?[...(row[key] || []),item.id]:(row[key] || []).filter(x=>x!==item.id);}));
    line.append(label);if(isSource)line.append(button('对照',()=>revealExcerpt(item)));choices.append(line);
  }
  container.append(choices);
}

function drawRollPlan(form,row,disabled){
  const plan=row.plan, wrap=node('fieldset');wrap.append(node('legend','骰法'));
  const select=(label,values,value,change)=>{
    const control=node('select');options(control,values,value);control.disabled=disabled;
    control.addEventListener('change',()=>session.edit(()=>change(control.value),{rebuild:true}));
    const line=node('label',label);line.append(control);wrap.append(line);
  };
  const input=(label,target,key,numeric=false)=>{
    const control=node('input');control.type=numeric?'number':'text';control.value=target[key];control.disabled=disabled;
    if(numeric){control.min=0;control.max=2;}else control.required=true;
    control.addEventListener('input',()=>session.edit(()=>{target[key]=numeric?Number(control.value):control.value;}));
    const line=node('label',label);line.append(control);wrap.append(line);
  };
  select('类型',[['percentile','百分骰检定'],['dice','数值骰'],['sanity','理智检定']],plan.kind,
    kind=>{row.plan=newRollPlan(kind);});
  if(plan.kind==='percentile'){
    select('检定项',[['skill','技能'],['attribute','属性'],['luck','幸运']],plan.field.kind,kind=>{
      plan.field={kind,key:kind==='luck'?'luck':''};
      if(kind==='luck')Object.assign(plan,{difficulty:'regular',bonus:0,penalty:0});
    });
    if(plan.field.kind!=='luck'){
      input('技能或属性编号（例如 psychology）',plan.field,'key');
      select('难度',[['regular','普通'],['hard','困难'],['extreme','极难']],plan.difficulty,v=>{plan.difficulty=v;});
      input('奖励骰数量',plan,'bonus',true);input('惩罚骰数量',plan,'penalty',true);
    }
  }else if(plan.kind==='dice')input('骰式（例如 1d6）',plan,'expression');
  else{input('成功损失骰式',plan,'success_loss');input('失败损失骰式',plan,'failure_loss');}
  form.append(wrap);
}
function drawForm(s){
  const p=s.editor,body=$('editor-body');body.replaceChildren();
  if(section==='history'){drawHistory(s);return;}
  const disabled=!editable(s);let row=p,selectedId=null;
  if(section!=='overview'){
    const list=packageEntries(p,section),picker=node('div','','entry-picker'),select=node('select');
    if(!list.some(r=>r.id===selected[section]))selected[section]=list[0]?.id;
    options(select,list.map(({id,row:r},i)=>[id,r.title || r.name || r.purpose || (section==='excerpts'?r.text.slice(0,35):section==='connections'?r.origin+' → '+r.destination:section==='hidden_checks'?'暗骰 '+(i+1):'先后关系 '+(i+1))]),selected[section]);
    select.setAttribute('aria-label','选择'+packageSections(p).find(v=>v[0]===section)[1]+'条目');
    select.addEventListener('change',()=>{selected[section]=select.value;editorKey='';render(s);});picker.append(select);
    if(section!=='excerpts'){
      const add=button('＋ 添加',()=>session.edit(pkg=>{const item=newItem(section,pkg,()=>crypto.randomUUID());selected[section]=addPackageItem(pkg,section,item);},{rebuild:true}));
      add.dataset.editControl='true';
      add.disabled=disabled;picker.append(add);
    }
    body.append(picker);const picked=list.find(r=>r.id===selected[section]);row=picked?.row;selectedId=picked?.id;
    if(!row){body.append(node('p',section==='excerpts'?'从右侧原文选中文字，再点击“加入摘录”。':'尚无条目，可以根据原文添加。','empty-note'));return;}
  }
  const form=node('form');form.id='manuscript-form';form.addEventListener('submit',event=>event.preventDefault());
  for(const [key,label,type] of definitionFields(p,section)){
    const id='edit-'+key;
    if(type==='rollPlan'){drawRollPlan(form,row,disabled);continue;}
    if(['sources','entities','materials'].includes(type)){form.append(node('p',label,'field-help'));sourceChoices(form,key,row,p,disabled);continue;}
    if(type==='check'){
      const n=node('label','','check-label'),input=node('input');input.type='checkbox';input.id=id;input.checked=!!row[key];input.disabled=disabled;
      input.addEventListener('change',()=>session.edit(()=>row[key]=input.checked));n.append(input,document.createTextNode(label));form.append(n);continue;
    }
    const l=node('label',label);l.htmlFor=id;form.append(l);let input;
    if(['text','long','lines','optionalLong'].includes(type)){
      input=node(type==='text'?'input':'textarea');if(type==='text')input.type='text';else input.rows=key==='background'?8:4;
      input.value=type==='lines'?(row[key] || []).join('\n'):(row[key] || '');input.required=!['lines','optionalLong'].includes(type);
      input.addEventListener('input',()=>session.edit(()=>row[key]=type==='lines'?input.value.split('\n').filter(t=>t.trim()):input.value));
    }else{
      input=node('select');let values=[];
      if(type==='entityKind')values=[['character','人物'],['creature','生物'],['location','地点'],['item','物品']];
      if(type==='occurrence')values=[['once','只发生一次'],['repeatable','允许合理再次发生']];
      if(type==='constraintKind')values=p.schema_version==='2.0'?[['event','事件之间']]:[['phase','阶段之间'],['event','事件之间']];
      if(type==='phases')values=[['','请选择阶段'],...(p.phases || []).map(v=>[v.id,v.title])];
      if(type==='locations')values=[['','请选择地点'],...p.entities.filter(e=>e.kind==='location').map(e=>[e.id,e.name])];
      if(type==='before' || type==='after')values=[['','请选择条目'],...p[row.kind==='phase'?'phases':'events'].map(v=>[v.id,v.title])];
      if(type==='document')values=p.sources.map(v=>[v.id,v.path]);
      options(input,values,row[key]);input.required=true;
      input.addEventListener('change',()=>session.edit(()=>{row[key]=input.value;if(type==='constraintKind'){row.before_id='';row.after_id='';}},{rebuild:type==='constraintKind'}));
    }
    input.id=id;input.disabled=disabled;form.append(input);
  }
  if(section!=='overview'){
    const remove=button('移除这个条目',()=>{
      const dependencies=dependentItems(p,section,selectedId);
      if(dependencies.length)return showMessage('请先调整仍在引用此条目的内容：'+dependencies.join('、'));
      if(['phases','excerpts'].includes(section) && p[section].length===1)return showMessage('至少保留一个阶段和一条原文摘录。');
      session.edit(pkg=>removePackageItem(pkg,section,selectedId),{rebuild:true});
    },'quiet-button entry-remove');remove.disabled=disabled;form.append(remove);
    remove.dataset.editControl='true';
  }
  body.append(form);
}
function drawHistory(s){
  const body=$('editor-body');body.append(button('读取修订与审核历史',()=>session.history()));
  for(const r of s.revisions){const card=node('article','','history-card');card.append(node('h3','内容修订 '+r.revision),node('p',new Date(r.created_at*1000).toLocaleString()),button('对照此修订',()=>session.inspectRevision(r.revision)));body.append(card);}
  for(const c of s.confirmations){const card=node('article','','history-card');const current=c.confirmation_id===s.detail.view.confirmation_id;
    card.append(node('h3',(current?'当前确认':'历史审核')+' · 内容修订 '+c.revision),node('p',(c.confirmation.scope==='slice'?'局部内容':'完整模组')+' · '+c.confirmation.confirmed_on),node('p',c.confirmation.evidence.text));
    if(!current)card.append(node('p','此审核不授予当前稿发布资格。'));body.append(card);}
  if(s.revisions.length && s.revisions.length%50===0 || s.confirmations.length && s.confirmations.length%50===0)body.append(button('加载更多历史',()=>session.history({more:true})));
  if(s.historical){const card=node('section','','history-card');card.append(node('h3','正在对照：内容修订 '+s.historical.revision));
    const p=s.historical.material.draft.package;
    for(const [group,label] of packageSections(p).filter(v=>v[0]!=='history')){
      const rows=group==='overview'?[p]:packageEntries(p,group).map(e=>e.row);card.append(node('h4',label));
      for(const row of rows)for(const [key,name,type] of definitionFields(p,group)){
        const value=row[key];const text=Array.isArray(value)?value.join('、'):typeof value==='boolean'?(value?'是':'否'):String(value ?? '');
        card.append(node('p',name+'：'+text,'historical-preview'));
      }
    }
    if(s.detail.view.status!=='published')card.append(button('以此修订继续编辑（仍需保存与审核）',()=>session.restoreHistorical(),'button secondary'));body.append(card);
  }
}
function revealExcerpt(excerpt){sourceId=excerpt.document_id;sourceKey='';drawSources(session.state);const area=$('source-text'),start=area.value.indexOf(excerpt.text);area.focus();if(start>=0)area.setSelectionRange(start,start+excerpt.text.length);$('source-selection-note').textContent='正在对照引用：'+excerpt.text.slice(0,110);}
function drawSources(s){
  const sources=s.detail.material.sources;if(!sources.some(r=>r.document.id===sourceId))sourceId=sources[0]?.document.id;
  const key=s.detail.view.draft_id+'|'+sourceId;
  if(sourceKey!==key){sourceKey=key;options($('source-select'),sources.map(r=>[r.document.id,r.document.path]),sourceId);$('source-text').value=sources.find(r=>r.document.id===sourceId)?.text || '';}
  $('source-excerpt-add').disabled=!editable(s);
  if($('preparation-notes-body').dataset.draft!==s.detail.view.draft_id){
    const box=$('preparation-notes-body');box.replaceChildren();box.dataset.draft=s.detail.view.draft_id;
    const draft=s.detail.material.draft;
    for(const issue of draft.review_issues)box.append(node('p',issue.statement));
    for(const note of draft.analysis_notes){box.append(node('p',note.analysis.summary));for(const q of note.analysis.open_questions || [])box.append(node('p',q));
      for(const f of note.analysis.findings || [])box.append(node('p',(f.basis==='explicit'?'原文明确：':f.basis==='inferred'?'准备时的解释：':'尚待核实：')+f.statement));}
    if(!box.children.length)box.append(node('p','这份来源没有附带准备分析。仍须核对原文。'));
  }
}

function render(s){
  $('author-login').hidden=!!s.identity;$('author-app').hidden=!s.identity;$('author-logout').hidden=!s.identity;
  $('author-login-submit').disabled=s.busy;
  const text=localMessage || (s.error?(messages[s.error] || '操作未完成，请重新读取或检查输入。'):s.pending?(s.pending.receipt?'操作已提交，正在核对当前版本。':'操作结果尚未确认，请用原请求恢复。'):s.notice);
  $('author-feedback').hidden=!text;$('author-feedback-text').textContent=text || '';$('author-login-error').hidden=!s.error || !!s.identity;$('author-login-error').textContent=s.error?(messages[s.error] || '登录未完成，请检查账号或服务连接。'):'';
  $('author-retry').hidden=!s.pending;$('author-retry').disabled=s.busy;$('author-compare').hidden=!s.conflict;$('author-compare').disabled=s.busy;
  if(!s.identity){
    $('editor-body').replaceChildren();$('library-list').replaceChildren();$('source-text').value='';$('preparation-notes-body').replaceChildren();$('preparation-notes-body').dataset.draft='';
    $('source-select').replaceChildren();$('review-statement').value='';$('author-title').textContent='';$('remote-comparison').hidden=true;
    for(const id of ['author-meta','author-status','source-selection-note','review-target','publish-target','derive-target','remote-description','author-feedback-text'])$(id).textContent='';
    $('author-feedback').hidden=true;$('author-login-name').value='';
    $('review-panel').hidden=true;$('publish-panel').hidden=true;$('derive-panel').hidden=true;editorKey='';sourceKey='';deriveTarget=null;publishTarget=null;localMessage=null;return;
  }
  drawLibrary(s);$('library-refresh').disabled=s.busy || !!s.pending;
  $('author-empty').hidden=!!s.detail;$('author-editor').hidden=!s.detail;
  $('derive-panel').hidden=!deriveTarget;
  if(deriveTarget)$('derive-target').textContent=(deriveTarget.release?.title || s.detail?.view.title || '')+' · '+(deriveTarget.release?.version || s.detail?.view.version || '');
  if(!s.detail)return;
  const v=s.detail.view;$('author-title').textContent=v.title;$('author-meta').textContent=v.version+' · 内容修订 '+v.revision;$('author-status').textContent=statusLabel(v.status);
  $('author-save-state').textContent=s.dirty?'有未保存修改':v.status==='published'?'此版本已固定，修改请创建修订版':'当前稿已保存';
  $('draft-save').disabled=!editable(s) || !s.dirty;$('draft-review').disabled=s.busy || !!s.pending || s.dirty || s.conflict || v.status!=='draft';
  $('draft-publish').hidden=v.status!=='confirmed';$('draft-publish').disabled=s.busy || !!s.pending || s.dirty || s.conflict;
  $('draft-fork').disabled=s.busy || !!s.pending || s.dirty;
  $('review-panel').hidden=!s.review;if(s.review)$('review-target').textContent=v.title+' · '+v.version+' · 内容修订 '+v.revision+'；确认仅覆盖这份已保存材料。';
  for(const n of $('review-form').elements)n.disabled=s.busy || !!s.pending;
  if(publishTarget && (publishTarget!==v.draft_id+'|'+v.state_version || s.dirty || s.pending))publishTarget=null;
  $('publish-panel').hidden=!publishTarget;if(publishTarget)$('publish-target').textContent=v.title+' · '+v.version+' · '+(s.detail.confirmation?.scope==='slice'?'已确认局部内容':'已确认完整模组');
  $('remote-comparison').hidden=!s.remote;if(s.remote)$('remote-description').textContent='服务器当前为内容修订 '+s.remote.view.revision+'（'+statusLabel(s.remote.view.status)+'）。载入会替换本页未保存的修改。';
  const key=v.draft_id+'|'+s.editorVersion+'|'+section+'|'+(section==='history'?s.revisions.length+'|'+s.confirmations.length+'|'+s.historical?.revision:'');
  if(editorKey!==key){editorKey=key;if(!packageSections(s.editor).some(v=>v[0]===section))section='overview';$('editor-tabs').replaceChildren();for(const [id,label] of packageSections(s.editor)){const b=button(label,()=>{section=id;editorKey='';render(s);});b.setAttribute('aria-pressed',String(id===section));$('editor-tabs').append(b);}drawForm(s);}
  // Busy changes must affect existing form controls without replacing a focused text field.
  for(const n of $('manuscript-form')?.elements || [])n.disabled=!editable(s);
  for(const n of document.querySelectorAll('[data-edit-control]'))n.disabled=!editable(s);
  $('editor-guidance').textContent=section==='constraints'?'只记录有原文依据的必要先后；不把所有调查排列成路线。':section==='events'?'关键与可选信息分开。条目的显示顺序不代表发生顺序。':v.status==='published'?'这是固定发布稿。请创建修订版后再修改。':s.editor.schema_version==='2.0'?'拆解帮助 Agent 理解场景原文，具体行动与主持仍由 Agent 判断。':'拆解帮助 Agent 理解原文，具体行动与阶段内主持仍由 Agent 判断。';
  drawSources(s);
}

$('author-login-form').addEventListener('submit',act(async()=>{const password=$('author-password').value;$('author-password').value='';localMessage=null;await session.login($('author-server').value,$('author-login-name').value.trim(),password);}));
$('author-logout').addEventListener('click',act(()=>session.logout()));
$('library-refresh').addEventListener('click',act(()=>{localMessage=null;return session.refresh();}));
$('library-search').addEventListener('input',()=>drawLibrary(session.state));
for(const b of $('library-tabs').children)b.addEventListener('click',()=>{library=b.dataset.library;drawLibrary(session.state);});
$('library-more').addEventListener('click',act(()=>session.more(library)));
$('author-retry').addEventListener('click',act(()=>session.retry()));$('author-compare').addEventListener('click',act(()=>session.compareRemote()));
$('remote-load').addEventListener('click',act(()=>{if(discard()){localMessage=null;session.loadRemote();}}));
$('draft-save').addEventListener('click',act(()=>{localMessage=null;const error=validatePackage(session.state.editor);if(error)return showMessage(error);return session.save();}));
$('draft-review').addEventListener('click',act(()=>{localMessage=null;$('review-statement').value='';$('review-sources-check').checked=false;$('review-order-check').checked=false;session.prepareReview();$('review-statement').focus();}));
$('review-cancel').addEventListener('click',()=>session.cancelReview());$('review-form').addEventListener('submit',act(()=>session.confirm($('review-scope').value,$('review-statement').value)));
$('draft-publish').addEventListener('click',()=>{publishTarget=session.state.detail.view.draft_id+'|'+session.state.detail.view.state_version;render(session.state);});
$('publish-cancel').addEventListener('click',()=>{publishTarget=null;render(session.state);});$('publish-submit').addEventListener('click',act(()=>session.publish()));
$('draft-fork').addEventListener('click',()=>{deriveTarget={draft:true};$('derive-version').value='';render(session.state);$('derive-version').focus();});
$('derive-cancel').addEventListener('click',()=>{deriveTarget=null;render(session.state);});
$('derive-form').addEventListener('submit',act(async()=>{const target=deriveTarget,version=$('derive-version').value;deriveTarget=null;await(target?.release?session.deriveRelease(target.release,version):session.fork(version));}));
$('source-select').addEventListener('change',()=>{sourceId=$('source-select').value;sourceKey='';drawSources(session.state);});
$('source-excerpt-add').addEventListener('click',act(()=>{
  const s=session.state,document=s.detail.material.sources.find(r=>r.document.id===sourceId),area=$('source-text');
  const excerpt=exactExcerpt(s.editor,document,area.selectionStart,area.selectionEnd,()=>crypto.randomUUID());
  if(!excerpt)return showMessage('请先在原文中选取需要引用的文字。');
  session.edit(p=>{if(!p.excerpts.some(e=>e.id===excerpt.id))p.excerpts.push(excerpt);section='excerpts';selected.excerpts=excerpt.id;},{rebuild:true});
}));
window.addEventListener('beforeunload',event=>{if(session.state.dirty || session.state.pending){event.preventDefault();event.returnValue='';}});
render(session.state);
