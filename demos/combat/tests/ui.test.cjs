'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class Element {
  constructor(tag = 'div') { this.tag = tag; this.children = []; this.listeners = {}; this.style = {}; this.value = ''; this.hidden = false; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  set textContent(text) { this.children = []; this.text = text; }
  get textContent() { return this.text || this.children.map(child => child.textContent).join(''); }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  querySelector() { return new Element('option'); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  requestSubmit(submitter) { this.listeners.submit?.({ preventDefault() {}, submitter }); }
}
const initial = () => ({ version: 0, title: 'test', location: '巷口', mode: 'model', round: 1,
  actors: [{ id: '0', name: '林岚', side: 'pc', status: '仍能行动', weapon: '短棍', condition: '未受伤', hp: 12, max_hp: 12, dex: 60, brawl: 60, dodge: 45 }],
  allowed: ['dodge', 'fight_back'], decision: '选择回应', ended: false, rolls: [],
  history: [{ role: 'keeper', text: '<img src=x onerror=alert(1)>\n\n**木棍**挥来。' }],
  paused: false, work_ref: null, confirmation: null, model_calls: 0, segment_limit: 24, can_question:true, active_request_kind:null,
  limits: { calls_per_segment: 24, max_output_tokens: 32768, timeout_seconds: 360 },
  targets: [{ ref: '1', name: '对手' }] });

async function browser(fetcher,search='') {
  const html = fs.readFileSync(path.join(__dirname, '../src/web/index.html'), 'utf8');
  const elements = Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(match => [match[1], new Element()]));
  for(const [id,element] of Object.entries(elements))element.id=id;
  const calls = [];
  const document = { getElementById: id => { assert.ok(elements[id], `missing HTML element ${id}`); return elements[id]; },
    createElement: tag => new Element(tag), createTextNode: text => ({ tag: '#text', textContent: text }) };
  const code = fs.readFileSync(path.join(__dirname, '../src/web/page.mjs'), 'utf8').replace('export function markdown', 'function markdown');
  const fetch = async (url, options) => { calls.push({ url, options }); return fetcher(url, options); };
  const context = { document, fetch, URLSearchParams, location:{search}, crypto: { randomUUID: () => 'ui-command' } };
  await vm.runInNewContext(`(async () => { ${code}\n })()`, context);
  return { elements, calls };
}
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const nextTick = () => new Promise(resolve => setTimeout(resolve, 20));

test('squad link initializes selected new fixture only when no current session',async()=>{
  const {calls}=await browser(url=>response(url==='/healthz'?{model_available:true}:url==='/api/state'?{detail:'no current session'}:initial(),url==='/api/state'?401:200),'?scenario=squad&opening=attack&loadout=club');
  const body=JSON.parse(calls.find(c=>c.url==='/api/new').options.body);
  assert.equal(body.scenario,'squad');assert.equal(body.opening,'attack');assert.equal(body.loadout,'club');
  const existing=await browser(url=>response(url==='/healthz'?{model_available:true}:{...initial(),scenario:'squad'}),'?scenario=squad&opening=attack');
  assert.equal(existing.calls.filter(c=>c.url==='/api/new').length,0);
  const other=await browser(url=>response(url==='/healthz'?{model_available:true}:{...initial(),scenario:'duel'}),'?scenario=squad&opening=attack');
  assert.equal(JSON.parse(other.calls.find(c=>c.url==='/api/new').options.body).scenario,'squad');
});

test('inventory shows owned selected weapon and accessible ground weapon',async()=>{
  const data=initial();data.equipment=[{ref:'weapon_0',name:'短棍',holder:'0',equipped:true,position:''},{ref:'ground_knife',name:'小刀',holder:null,equipped:false,description:'旧描述：仍在地上，尚无人持有'}];
  const {elements}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.match(elements.equipment.textContent,/短棍.*当前使用/);assert.match(elements.equipment.textContent,/小刀.*现场已记录物件/);assert.doesNotMatch(elements.equipment.textContent,/旧描述|尚无人持有/);
});

test('equipped axe shows its specialty instead of the brawl value', async () => {
  const data = initial();
  data.actors[0].brawl = 80;
  data.actors[0].attack_skill = { skill_key: 'axe', skill_label: '格斗（斧）', target: 20 };
  data.loadout = 'axe';
  const { elements } = await browser(url => response(url === '/healthz' ? { model_available: true } : data));
  assert.match(elements.actors.textContent, /格斗（斧） 20/);
  assert.equal(elements['new-loadout'].value, 'axe');
});

test('new encounter includes the selected weapon loadout', async () => {
  const { elements, calls } = await browser(url => response(url === '/healthz' ? { model_available: true } : initial()));
  elements['new-mode'].value = 'model';
  elements['new-opening'].value = 'attack';
  elements['new-scenario'].value = 'duel';
  elements['new-loadout'].value = 'knife';
  elements['new-form'].listeners.submit({ preventDefault() {} });
  await nextTick();
  const request = calls.find(c => c.url === '/api/new');
  assert.equal(JSON.parse(request.options.body).loadout, 'knife');
});

test('real page module renders safe Markdown and both response choices', async () => {
  const { elements } = await browser(url => response(url === '/healthz' ? { model_available: true } : initial()));
  assert.equal(elements.choices.children.length, 2);
  assert.match(elements.history.textContent, /<img/);
  const tags = [];
  function visit(node) { tags.push(node.tag); for (const child of node.children || []) visit(child); }
  visit(elements.history);
  assert.ok(tags.includes('strong'));
  assert.ok(!tags.includes('img'));
  assert.equal(elements.message.disabled, false);
});

test('response choice creates confirmation and never doubles as a roll click', async () => {
  const after = { ...initial(), version: 1, allowed: [], decision: '确认掷骰', confirmation: {
    ref: 'check_1', label: '闪避检定', target: 45, bonus: 0, penalty: 0, reasons: [], modifiable: true } };
  const { elements, calls } = await browser(url => response(url === '/healthz' ? { model_available: true } : url === '/api/action' ? after : initial()));
  elements.choices.children[0].listeners.click();
  await nextTick();
  const requests = calls.filter(call => call.url === '/api/action');
  assert.equal(requests.length, 1);
  assert.equal(JSON.parse(requests[0].options.body).action, 'dodge');
  assert.equal(JSON.parse(requests[0].options.body).expected_version, 0);
  assert.equal(elements.decision.textContent, '确认掷骰');
  assert.equal(elements.confirmation.hidden, false);
  assert.equal(elements.message.disabled, false);
  assert.equal(elements.send.disabled, true);
  assert.equal(elements.ask.disabled, false);
  assert.equal(calls.filter(call => call.url === '/api/confirm').length, 0);
});

test('Chinese composition does not submit; continuation binds saved work and current version', async () => {
  const data = { ...initial(), paused: true, work_ref: 'saved_work', version: 9 };
  const { elements, calls } = await browser(url => response(url === '/healthz' ? { model_available: true } : data));
  let prevented = false;
  elements.message.listeners.keydown({ key: 'Enter', ctrlKey: true, isComposing: true, preventDefault() { prevented = true; } });
  assert.equal(prevented, false);
  assert.equal(calls.filter(call => call.url === '/api/action').length, 0);
  assert.equal(elements.continue.hidden, false);
  elements.continue.listeners.click();
  await nextTick();
  const body = JSON.parse(calls.find(call => call.url === '/api/continue').options.body);
  assert.equal(body.work_ref, 'saved_work');
  assert.equal(body.expected_version, 9);
  assert.equal(body.action, 'continue');
});

test('confirmation posts only the current card and hides modify for mandatory followup', async () => {
  const data = { ...initial(), allowed: [], confirmation: { ref: 'con_1', label: '重伤体质', target: 60, bonus: 0, penalty: 0, reasons: ['已重伤'], modifiable: false } };
  const { elements, calls } = await browser(url => response(url === '/healthz' ? { model_available: true } : data));
  assert.equal(elements.modify.hidden, true);
  elements['confirm-roll'].listeners.click();
  await nextTick();
  const body = JSON.parse(calls.find(call => call.url === '/api/confirm').options.body);
  assert.equal(body.confirmation_ref, 'con_1');
  assert.equal(body.action, 'confirm');
});

test('failed save reloads a locked card and resumes the same check without offering a new roll', async () => {
  const card = { ref: 'check_1', label: '检定', target: 45, modifiable: true };
  const plan = { ...initial(), allowed: [], confirmation: card };
  const saved = { ...plan, confirmation: { ...card, roll_saved: true, modifiable: false } };
  const next = { ...plan, version: 1, confirmation: { ...card, ref: 'next', modifiable: false } };
  let attempts = 0;
  const { elements, calls } = await browser(url => {
    if (url === '/healthz') return response({ model_available: true });
    if (url === '/api/confirm') return ++attempts === 1 ? response({ detail: '保存失败' }, 503) : response(next);
    return response(attempts ? saved : plan);
  });
  assert.equal(elements.modify.hidden, false);
  elements['confirm-roll'].listeners.click();
  await nextTick();
  assert.equal(elements.modify.hidden, true);
  assert.equal(elements['confirm-roll'].textContent, '继续结算');
  elements.modify.listeners.click();
  elements['confirm-roll'].listeners.click();
  await nextTick();
  assert.equal(calls.some(c => c.url === '/api/modify'), false);
  assert.deepEqual(calls.filter(c => c.url === '/api/confirm').map(c => JSON.parse(c.options.body).confirmation_ref), ['check_1','check_1']);
  assert.equal(elements['confirm-roll'].textContent, '确认本次掷骰');
});

test('team attacks select an explicit target and ally has no player HP card', async () => {
  const data = { ...initial(), allowed: ['attack', 'pass'], targets: [{ref: '1', name: '甲'}, {ref: '3', name: '乙'}] };
  data.actors.push({ id: '2', name: '同伴', side: 'pc', status: '仍能行动', condition: '未受伤', weapon: '棍' });
  const { elements, calls } = await browser(url => response(url === '/healthz' ? { model_available: true } : data));
  assert.equal(elements.choices.children.length, 3);
  assert.ok(!elements.actors.textContent.includes('undefined'));
  elements.choices.children[1].listeners.click();
  await nextTick();
  const body = JSON.parse(calls.find(call => call.url === '/api/action').options.body);
  assert.equal(body.target_ref, '3');
});

test('same composer sends question to readonly route and labels question history',async()=>{
  const after={...initial(),version:1,history:[{role:'keeper',text:'解释已保存',request_kind:'question'}]};
  const {elements,calls}=await browser(url=>response(url==='/healthz'?{model_available:true}:url==='/api/question'?after:initial()));
  elements.message.value='只问规则';elements['command-form'].requestSubmit(elements.ask);await nextTick();
  const sent=JSON.parse(calls.find(c=>c.url==='/api/question').options.body);
  assert.equal(sent.request_kind,'question');assert.equal(sent.action,'message');assert.equal(sent.expected_version,0);
  assert.match(elements.history.textContent,/答疑/);assert.equal(calls.filter(c=>c.url==='/api/action').length,0);
});

test('question during confirmation keeps card and keyboard cannot submit an action',async()=>{
  const data={...initial(),allowed:[],confirmation:{ref:'saved_card',label:'技能检定',target:45,modifiable:true}};
  const after={...data,version:2};
  const {elements,calls}=await browser(url=>response(url==='/healthz'?{model_available:true}:url==='/api/question'?after:data));
  elements.message.value='解释当前计划';
  elements.message.listeners.keydown({key:'Enter',ctrlKey:true,isComposing:false,preventDefault(){}});await nextTick();
  assert.equal(calls.filter(c=>c.url==='/api/action').length,0);
  elements.message.listeners.keydown({key:'Enter',ctrlKey:true,shiftKey:true,isComposing:false,preventDefault(){}});await nextTick();
  assert.equal(calls.filter(c=>c.url==='/api/question').length,1);assert.equal(elements.confirmation.hidden,false);
  elements['confirm-roll'].listeners.click();await nextTick();
  const confirm=JSON.parse(calls.find(c=>c.url==='/api/confirm').options.body);
  assert.equal(confirm.confirmation_ref,'saved_card');assert.equal(confirm.expected_version,2);
});

test('ended encounter still permits questions but not new actions',async()=>{
  const data={...initial(),ended:true,allowed:[]};
  const {elements}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.equal(elements['command-form'].hidden,false);assert.equal(elements.ask.disabled,false);assert.equal(elements.send.disabled,true);
});

test('paused question continues same work with a question-specific label',async()=>{
  const data={...initial(),paused:true,work_ref:'question_work',active_request_kind:'question',can_question:false};
  const {elements,calls}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.equal(elements.continue.textContent,'继续回答这个问题');assert.equal(elements.ask.disabled,true);
  elements.continue.listeners.click();await nextTick();
  const body=JSON.parse(calls.find(c=>c.url==='/api/continue').options.body);assert.equal(body.work_ref,'question_work');
});

test('rules mode does not silently invoke a model for questions',async()=>{
  const data={...initial(),mode:'rules',can_question:false};
  const {elements,calls}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.equal(elements.ask.disabled,true);assert.equal(elements.message.disabled,true);
  elements.message.value='不能误提交';elements['command-form'].requestSubmit(elements.ask);await nextTick();
  assert.equal(calls.filter(c=>c.url==='/api/question').length,0);
});


test('general check shows target and cost without previewing outcomes',async()=>{
  const data=initial();data.confirmation={ref:'g1',kind:'general_check',label:'跳跃检定',target:20,base_target:40,difficulty:'hard',modifiable:true,bonus:1,penalty:0,reasons:['翻过障碍'],success:'越过货箱',failure:'未能越过',uses_action:true};
  const {elements}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.match(elements['confirmation-plan'].textContent,/困难要求 ≤ 20（原值 40）/);
  assert.match(elements['confirmation-plan'].textContent,/翻过障碍\n消耗本次主动行动/);
  assert.doesNotMatch(elements['confirmation-plan'].textContent,/成功：|失败：|越过货箱|未能越过|undefined/);
  assert.equal(elements.modify.hidden,false);
});

test('scheduled effects render safely and disappear after expiry',async()=>{
  const data=initial();data.effects=[{remaining:2,next_boundary:3,description:'烟雾。<script>alert(1)</script>'}];
  const {elements}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.equal(elements['effect-details'].hidden,false);
  assert.match(elements.effects.textContent,/<script>.*第 3 轮末.*剩余 2 次/);
  assert.equal(elements.effects.children[0].tag,'p');
  const empty=await browser(url=>response(url==='/healthz'?{model_available:true}:initial()));
  assert.equal(empty.elements['effect-details'].hidden,true);
});

test('waiting button sends exactly one versioned wait_round action', async () => {
  const data = { ...initial(), allowed: ['wait_round'], version: 7 };
  const { elements, calls } = await browser(url => response(url === '/healthz' ? { model_available: true } : data));
  assert.equal(elements.choices.children.length, 1);
  const button = elements.choices.children[0];
  assert.equal(button.textContent, '等待一轮');
  await button.listeners.click();
  const requests = calls.filter(call => call.url === '/api/action');
  assert.equal(requests.length, 1);
  const sent = JSON.parse(requests[0].options.body);
  assert.equal(sent.action, 'wait_round');
  assert.equal(sent.expected_version, 7);
});

test('warehouse opening cancellation keeps external event and allows only retry or question', async () => {
  const base={...initial(),scenario:'warehouse',round:0,allowed:[],
    objects:[{name:'账本',holder:'0'}],confirmation:{kind:'general_check',ref:'notice_a',modifiable:true,
      label:'侦查检定',target:60,success:'察觉',failure:'未察觉'}};
  const {elements,calls}=await browser((url,options)=>{
    if (url==='/healthz') return response({model_available:true});
    if (url==='/api/modify') return response({...base,version:1,allowed:['retry_opening'],confirmation:null});
    if (url==='/api/action') return response({...base,version:2});
    return response(base);
  });
  assert.equal(elements.round.textContent,'开场判定');
  assert.match(elements.equipment.textContent,/账本 · 你持有/);
  assert.equal(elements.modify.textContent,'取消本次检定');
  elements.modify.listeners.click();
  await nextTick();
  assert.equal(elements.send.disabled,true);
  assert.equal(elements.ask.disabled,false);
  assert.equal(elements.choices.children.length,1);
  elements.choices.children[0].listeners.click();
  await nextTick();
  assert.equal(JSON.parse(calls.at(-1).options.body).action,'retry_opening');
  assert.equal(elements.confirmation.hidden,false);
});

test('interrupted setup displays a restart button without a player card',async()=>{
  const data={...initial(),round:0,loading:true,allowed:[],actors:[],paused:true,can_question:false};
  const {elements}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.equal(elements.round.textContent,'场景准备');
  assert.equal(elements.continue.textContent,'继续准备场景');
  assert.equal(elements.send.disabled,true);
});

test('maneuver keeps its stated goal without disclosing the success plan',async()=>{
  const data=initial();
  data.confirmation={ref:'c',kind:'exchange_check',label:'战技检定',target:40,goal:'争夺账本',on_success:'尚未发生的转手'};
  const {elements}=await browser(url=>response(url==='/healthz'?{model_available:true}:data));
  assert.match(elements['confirmation-plan'].textContent,/战技目标：争夺账本/);
  assert.doesNotMatch(elements['confirmation-plan'].textContent,/成功后|尚未发生的转手|undefined/);
});
