export function conversationEntries(state) {
  const keepers = [...state.story.items.values()].map(message=>({key:'keeper:'+message.message_id, role:'keeper',
    turn_id:message.payload.turn_id, version:message.payload.state_version, text:message.payload.text,
    name:'守秘人', message_id:message.message_id}));
  keepers.sort((a,b)=>a.version-b.version);
  const actions = [...(state.actions?.items.values() || [])].map(row=>({...row,key:'player:'+row.command_id,role:'player',status:'accepted'}));
  if (state.outgoing && !state.actions?.items.has(state.outgoing.command_id))
    actions.push({...state.outgoing,key:'player:'+state.outgoing.command_id,role:'player'});
  actions.sort((a,b)=>a.submitted_at.localeCompare(b.submitted_at) || a.command_id.localeCompare(b.command_id));
  const entries = [...keepers];
  for (const action of actions) {
    let index = entries.findIndex(row=>row.role==='keeper' && row.turn_id===action.turn_id);
    if (index < 0) index = entries.findIndex(row=>row.role==='keeper' && row.version>action.base_state_version);
    if (index < 0) entries.push(action); else entries.splice(index,0,action);
  }
  const combat = state.story.combat;
  if (combat && combat.character === state.character) {
    for (const row of combat.rows) {
      const entrance = entries.findIndex(item => item.role === "keeper" && item.turn_id === row.turn_id);
      const after = entries.findIndex(item => item.role === "keeper" && item.turn_id === row.post_turn);
      if (entrance < 0 && after < 0) continue;
      const lines = row.history.map((item,i) => ({
        key: "combat:" + row.post_turn + ":" + i, turn_id: row.turn_id,
        role: item.role === "keeper" ? "keeper" : "player", text: item.text, status:"accepted",
        name: (item.role === "keeper" ? "守秘人" : row.name) + (item.request_kind === "question" ? " · 答疑" : " · 战斗")
      }));
      entries.splice(entrance < 0 ? after : entrance+1, 0, ...lines);
    }
  }
  return entries;
}

export function createConversationView(doc = document) {
  const log = doc.getElementById('story-log'), scroll = doc.getElementById('story-scroll');
  let story = null; const nodes = new Map();
  const node = (tag,cls,text) => {const e=doc.createElement(tag);e.className=cls;if(text!==undefined)e.textContent=text;return e;};
  return state => {
    if (story !== state.story || state.phase !== 'room') {story=state.story;nodes.clear();log.replaceChildren();}
    if (state.phase !== 'room') return;
    const following = scroll.scrollHeight-scroll.clientHeight-scroll.scrollTop < 90;
    const entries = conversationEntries(state); let changed = false, sentHere = false;
    entries.forEach((entry,index)=>{
      let article = nodes.get(entry.key);
      if (!article) {
        if(entry.role==='player'&&entry.status==='sending')sentHere=true;
        article=node('article','story-entry chat-entry chat-entry--'+entry.role);
        article.dataset.conversationKey=entry.key;
        if(entry.message_id)article.dataset.messageId=entry.message_id;
        const meta=node('div','chat-meta');
        const mark=node('span','chat-mark',entry.role==='keeper'?'✦':'◇');mark.setAttribute('aria-hidden','true');
        meta.append(mark,node('strong','chat-name'),
          node('span','chat-role',entry.role==='keeper'?'KEEPER':'调查员'),node('span','chat-status'));
        const bubble=node('div','chat-bubble');bubble.append(node('p','story-text'));
        article.append(meta,bubble);nodes.set(entry.key,article);changed=true;
      }
      const put=(selector,text)=>{const el=article.querySelector(selector);if(el.textContent!==text)el.textContent=text;};
      put('.chat-name',entry.name);put('.story-text',entry.text);
      put('.chat-status',entry.role==='keeper'?String(index+1).padStart(2,'0')
        : {sending:'发送中…',uncertain:'接收结果待核对',failed:'未发送',accepted:''}[entry.status]);
      article.dataset.status=entry.status||'accepted';
      if (log.children[index] !== article) {log.insertBefore(article,log.children[index]||null);changed=true;}
    });
    const keys=new Set(entries.map(e=>e.key));
    for(const [key,article] of nodes)if(!keys.has(key)){article.remove();nodes.delete(key);}
    doc.getElementById('story-empty').hidden=entries.length>0;
    doc.getElementById('message-count').textContent=String(entries.length).padStart(2,'0');
    const status=doc.getElementById('conversation-status');
    status.hidden=!state.actionHistoryError;status.textContent=state.actionHistoryError||'';
    if(changed&&(following||sentHere))scroll.scrollTop=scroll.scrollHeight;
  };
}

export function mountDossierToggle(doc=document, storage=globalThis.localStorage) {
  const play=doc.getElementById('play'), panel=doc.getElementById('session-info');
  const button=doc.getElementById('toggle-dossier'), close=doc.getElementById('close-dossier');
  const key='coc.ui.dossier-collapsed.v1';let collapsed=doc.defaultView?.matchMedia('(max-width:680px)').matches||false;
  try{const saved=storage.getItem(key);if(saved!==null)collapsed=saved==='true';}catch{}
  const apply=()=>{
    play.classList.toggle('dossier-collapsed',collapsed);panel.hidden=collapsed;
    button.setAttribute('aria-expanded',String(!collapsed));
    button.querySelector('span').textContent=collapsed?'调查员资料':'收起资料';
    button.title=collapsed?'展开调查员资料':'收起调查员资料';
  };
  const set=value=>{
    collapsed=value;apply();try{storage.setItem(key,String(value));}catch{}
    if(!value && doc.defaultView?.matchMedia('(max-width:680px)').matches){
      close.focus({preventScroll:true});panel.scrollIntoView({block:'start',behavior:'auto'});
    }else button.focus({preventScroll:true});
  };
  button.addEventListener('click',()=>set(!collapsed));close.addEventListener('click',()=>set(true));apply();
  doc.addEventListener('keydown',event=>{if(event.key==='Escape'&&!collapsed)set(true);});
}
