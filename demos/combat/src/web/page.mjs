const $ = id => document.getElementById(id);
let state = null, busy = false, historyKey = '', available = true;
const copy = {
  retry_opening: ['重新确认察觉检定', '原事件保留，重新显示确认卡。'],
  wait_round: ['等待一轮', '所有人暂时无法行动，推进到本轮结束。'],
  dodge: ['侧身闪避', '先查看检定计划，再确认掷骰。'],
  fight_back: ['迎上反击', '先查看检定计划，再确认掷骰。'],
  attack: ['短棍攻击', '对手选择回应后，查看并确认检定。'],
  pass: ['暂不主动攻击', '保留之后受攻击时的回应机会，不获得额外加值。'],
};

function textNode(tag, text, className) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}
// A small safe subset: all untrusted content is added through text nodes.
export function markdown(element, text) {
  for (const paragraph of text.replace(/\r\n/g, '\n').split(/\n\s*\n/)) {
    const block = document.createElement(paragraph.startsWith('> ') ? 'blockquote' : 'p');
    const chunks = paragraph.replace(/^> /, '').split(/(\*\*[^*\n]+\*\*)/g);
    for (const chunk of chunks) block.append(chunk.startsWith('**') && chunk.endsWith('**')
      ? textNode('strong', chunk.slice(2, -2)) : document.createTextNode(chunk));
    element.append(block);
  }
}

async function api(path, body) {
  const response = await fetch(path, body === undefined ? { cache: 'no-store' } : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : '请求内容不适用于当前操作。');
    error.status = response.status;
    throw error;
  }
  return data;
}

function render(data) {
  if (state && data.version < state.version) return;
  state = data;
  $('case-title').textContent = data.title;
  $('location').textContent = data.location;
  const stage = data.loading ? '场景准备' : data.round === 0 ? '开场判定' : `第 ${data.round} 轮`;
  $('round').textContent = stage;
  const player = data.actors.find(actor => actor.side === 'pc');
  $('mobile-vitals').textContent = player ? `${stage} · HP ${player.hp}/${player.max_hp} · ${player.status}` : '';
  $('mode').textContent = data.mode === 'model' ? '模型主持' : '规则演练';
  $('usage').textContent = data.mode === 'model' ? `累计模型调用 ${data.model_calls} · 每段上限 ${data.segment_limit}` : '固定对手策略：回应时闪避，轮到时攻击。';
  const limits = data.limits;
  if (limits) $('limits-copy').textContent = `每段最多 ${limits.calls_per_segment} 次模型调用，每次最多 ${limits.max_output_tokens} 输出 token、${limits.timeout_seconds} 秒；继续处理使用同配置新处理段，累计用量与骰点保留。`;
  $('actors').replaceChildren();
  for (const actor of data.actors) {
    const card = textNode('article', '', 'actor' + (actor.condition !== '未受伤' ? ' damaged' : ''));
    const head = textNode('div', '', 'actor-head');
    head.append(textNode('span', actor.name, 'actor-name'), textNode('span', actor.id === '0' ? '你的调查员' : actor.side === 'pc' ? '同伴' : '对手', 'actor-role'));
    card.append(head);
    if (actor.id === '0') {
      const line = textNode('div', '', 'hp-line');
      line.append(textNode('span', '生命值'), textNode('span', `${actor.hp} / ${actor.max_hp}`));
      const track = textNode('div', '', 'hp-track'), fill = document.createElement('span');
      fill.style.width = `${Math.max(0, Math.min(100, actor.hp / actor.max_hp * 100))}%`;
      track.append(fill); card.append(line, track);
      const attack = actor.attack_skill;
      card.append(textNode('p', `${attack ? `${attack.skill_label} ${attack.target}` : `斗殴 ${actor.brawl}`} · 闪避 ${actor.dodge} · 敏捷 ${actor.dex}`));
    }
    card.append(textNode('p', `${actor.weapon} · ${actor.condition} · ${actor.status} · ${actor.can_participate ? '参战' : '暂不参战'}`));
    $('actors').append(card);
  }
  $('effects').replaceChildren();
  for (const effect of data.effects || []) {
    const target = data.actors.find(actor => actor.id === effect.target_ref)?.name || '';
    const duration = effect.remaining == null ? '持续至局面改变' : `剩余 ${effect.remaining} 次`;
    const when = effect.next_boundary ? `下次在第 ${effect.next_boundary} 轮末触发` : '轮末触发';
    $('effects').append(textNode('p', `${target} · ${effect.description} · ${when} · ${duration}`));
  }
  $('effect-details').hidden = !(data.effects || []).length;
  $('equipment').replaceChildren();
  for(const item of data.equipment||[]){
    const location=item.holder==='0'?item.equipped?'你持有 · 当前使用':'你持有':'现场已记录物件';
    $('equipment').append(textNode('p',`${item.name} · ${location}`));
  }
  for (const item of data.objects || []) {
    const owner = data.actors.find(actor => actor.id === item.holder);
    const where = item.holder === '0' ? '你持有' : owner ? owner.name + '持有' : '现场已记录物件';
    $('equipment').append(textNode('p', item.name + ' · ' + where));
  }
  const newHistoryKey = JSON.stringify(data.history);
  if (newHistoryKey !== historyKey) {
    historyKey = newHistoryKey;
    $('history').replaceChildren();
    for (const message of data.history) {
      const article = textNode('article', '', `message ${message.role}`);
      const byline = textNode('div', '', 'byline');
      const question=message.request_kind==='question';
      byline.append(textNode('span', message.role === 'keeper' ? question?'◇ 守秘人 · 答疑':'◇ 守秘人' : question?'林岚 · 询问':'林岚'), textNode('small', message.role === 'keeper' ? 'KEEPER' : 'INVESTIGATOR'));
      const body = textNode('div', '', 'body'); markdown(body, message.text);
      article.append(byline, body); $('history').append(article);
    }
    $('history').scrollTop = $('history').scrollHeight;
  }
  $('rolls').replaceChildren();
  for (const roll of data.rolls) {
    const card = textNode('div', '', 'roll' + (roll.level.endsWith('成功') ? ' success' : ''));
    card.append(textNode('span', `${roll.name} · ${roll.label}${roll.bonus ? ` · 奖励骰${roll.bonus}` : ''}${roll.penalty ? ` · 惩罚骰${roll.penalty}` : ''}`), textNode('b', String(roll.value)), textNode('span', `${roll.level}${roll.target == null ? '' : ` / ${roll.target}`}`));
    if (roll.candidates?.length > 1) card.append(textNode('small', `候选骰点 ${roll.candidates.join('、')}`));
    $('rolls').append(card);
  }
  $('roll-details').hidden = !data.rolls.length;
  $('roll-summary').textContent = `本次检定 · ${data.rolls.length} 项（点击展开）`;
  $('decision').textContent = data.decision;
  $('choices').replaceChildren();
  for (const action of data.allowed) {
    if (action === 'attack') {
      for (const target of data.targets || []) {
        const button = textNode('button', `攻击${target.name}`);
        button.type = 'button'; button.disabled = busy || data.paused;
        button.addEventListener('click', () => send({ action, target_ref: target.ref })); $('choices').append(button);
      }
      continue;
    }
    const button = textNode('button', copy[action][0]);
    button.type = 'button'; button.append(textNode('small', copy[action][1]));
    button.disabled = busy || data.paused;
    button.addEventListener('click', () => send({ action })); $('choices').append(button);
  }
  const confirmation = data.confirmation;
  $('confirmation').hidden = !confirmation || data.paused;
  if (confirmation) {
    $('confirmation-label').textContent = confirmation.label;
    const difficulty = { regular: '常规', hard: '困难', extreme: '极难' }[confirmation.difficulty];
    const numbers = confirmation.expression || `${difficulty ? `${difficulty}要求 ≤ ${confirmation.target}（原值 ${confirmation.base_target}）` : `技能 ${confirmation.target}`} · 奖励骰 ${confirmation.bonus || 0} · 惩罚骰 ${confirmation.penalty || 0}`;
    $('confirmation-plan').textContent = [numbers, ...(confirmation.reasons || []),
      ...(confirmation.goal ? [`战技目标：${confirmation.goal}`] : []),
      ...(confirmation.kind === 'general_check' ? [confirmation.uses_action ? '消耗本次主动行动' : '保留本次主动行动'] : [])].join('\n');
    $('modify').hidden = !confirmation.modifiable;
    $('modify').textContent = data.round===0 ? '取消本次检定' : '返回修改';
    $('confirm-roll').textContent = confirmation.roll_saved ? '继续结算' : '确认本次掷骰';
  }
  $('confirm-roll').disabled = busy;
  $('modify').disabled = busy;
  $('continue').hidden = !data.paused || busy;
  $('continue').disabled = busy;
  $('continue').textContent=data.loading?'继续准备场景':data.active_request_kind==='question'?'继续回答这个问题':'继续处理这次行动';
  const canAsk=data.mode==='model'&&data.can_question;
  const canAct=data.mode==='model'&&!data.ended&&!confirmation&&!data.allowed.includes('retry_opening');
  $('command-form').hidden = data.ended&&!canAsk;
  $('message').disabled = busy || data.paused || !(canAsk||canAct);
  $('send').disabled = busy || data.paused || !canAct;
  $('ask').disabled = busy || data.paused || !canAsk;
  const cardHint = confirmation?.roll_saved ? '骰点已保存，点击「继续结算」沿用原结果。'
    : confirmation?.modifiable ? (data.round===0 ? '点击「确认本次掷骰」执行，或取消本次检定。' : '点击「确认本次掷骰」执行，或点击「返回修改」重新选择。')
    : '请点击「确认本次掷骰」处理当前步骤。';
  $('input-hint').textContent = data.paused ? data.pause_reason : confirmation ? cardHint : data.mode !== 'model' ? '规则演练请使用行动按钮；自然语言问答需切换模型主持。' : data.ended ? '可以询问本次遭遇的已知情况与规则。' : '提交行动推进战斗；询问主持只作解释，不消耗行动。';
  $('new-mode').value = data.mode;
  $('new-loadout').value = data.loadout || 'club';
  $('new-scenario').value = data.scenario || 'duel';
  configureOpening();
  $('busy').hidden = !busy;
}

function configureOpening() {
  const story = $('new-scenario').value === 'warehouse';
  const options = $('new-opening').options;
  if (!options) return;
  $('new-loadout').disabled = story;
  if (!$('new-loadout').value) $('new-loadout').value='club';
  for (const option of options) {
    if (option.value === 'normal') option.hidden = !story;
    if (option.value === 'defend') option.textContent = story ? '看守突然争夺 · 我来察觉' : '对手先行动，体验回应';
    if (option.value === 'attack') option.textContent = story ? '我突然争夺 · 尝试隐蔽' : '我先行动';
  }
  if (!story && $('new-opening').value === 'normal') $('new-opening').value='defend';
}
$('new-scenario').addEventListener('change',configureOpening);

function setBusy(value) {
  busy = value;
  $('new-submit').disabled = value;
  if (state) render(state);
}

async function readState() {
  const data = await api('/api/state'); render(data); return data;
}

async function send(input, resumed = false) {
  if (busy || !state) return;
  const command = { command_id: crypto.randomUUID(), expected_version: state.version, message: '', request_kind: 'action', ...input };
  setBusy(true); $('error').hidden = true;
  try {
    const route = command.request_kind==='question'?'/api/question':['confirm', 'modify', 'continue'].includes(command.action) ? `/api/${command.action}` : '/api/action';
    render(await api(route, command));
    if (command.action === 'message') $('message').value = '';
  } catch (error) {
    $('error').textContent = error.message; $('error').hidden = false;
    try { await readState(); } catch (_) { /* Keep the last known state and input. */ }
  } finally { setBusy(false); }
}

async function newSession(mode, opening, scenario = 'duel', loadout = 'club') {
  setBusy(true); $('error').hidden = true;
  try {
    const data = await api('/api/new', { mode, opening, scenario, loadout });
    state = null; historyKey = ''; $('message').value = '';
    render(data); $('settings').close();
  } catch (error) { $('error').textContent = error.message; $('error').hidden = false; }
  finally { setBusy(false); }
}

$('command-form').addEventListener('submit', event => {
  event.preventDefault(); const message = $('message').value.trim();
  const kind=event.submitter?.id==='ask'?'question':'action';
  if (message&&!$(kind==='question'?'ask':'send').disabled) send({ action: 'message', message, request_kind: kind });
});
$('message').addEventListener('keydown', event => {
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    const button=$(event.shiftKey?'ask':'send');
    if(!button.disabled)$('command-form').requestSubmit(button);
  }
});
$('continue').addEventListener('click', () => { if (state?.paused) send({ action: 'continue', work_ref: state.work_ref }); });
$('confirm-roll').addEventListener('click', () => { if (state?.confirmation) send({ action: 'confirm', confirmation_ref: state.confirmation.ref }); });
$('modify').addEventListener('click', () => {
  if (state?.confirmation?.modifiable) send({ action: 'modify', confirmation_ref: state.confirmation.ref });
});
$('settings-open').addEventListener('click', () => $('settings').showModal());
$('settings-close').addEventListener('click', () => $('settings').close());
$('new-form').addEventListener('submit', event => { event.preventDefault(); newSession($('new-mode').value, $('new-opening').value, $('new-scenario').value, $('new-loadout').value || 'club'); });
$('refresh').addEventListener('click', () => readState().catch(error => { $('error').textContent = error.message; $('error').hidden = false; }));
try {
  const health = await api('/healthz'); available = health.model_available;
  $('new-mode').querySelector('[value=model]').disabled = !available;
  try {
    const current=await readState();
    const params=typeof location==='object'?new URLSearchParams(location.search):null;
    if(params?.get('scenario')==='squad'&&current.scenario!=='squad'){
      await newSession(available?'model':'rules',params.get('opening')==='defend'?'defend':'attack','squad',
        ['club','axe','knife'].includes(params.get('loadout'))?params.get('loadout'):'club');
    }
  } catch (error) {
    if (error.status === 401) {
      const params=typeof location==='object'?new URLSearchParams(location.search):null;
      const scenario=['duel','team','squad','warehouse'].includes(params?.get('scenario'))?params.get('scenario'):'duel';
      const opening=scenario==='warehouse'&&params?.get('opening')==='normal'?'normal':['attack','defend'].includes(params?.get('opening'))?params.get('opening'):'defend';
      const loadout=['club','axe','knife'].includes(params?.get('loadout'))?params.get('loadout'):'club';
      await newSession(available ? 'model' : 'rules',opening,scenario,loadout);
    } else throw error;
  }
} catch (error) { $('error').textContent = error.message; $('error').hidden = false; }
