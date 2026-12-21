import { EffectsSession } from './effects-session.mjs?rev=case-1';
import { ReadRetryApi } from './read-retry-api.mjs?rev=case-1';
import { PageError } from './api.mjs?rev=case-1';
import { canAct } from './page-session.mjs?rev=case-1';
import { exactKeys, recordId } from './sse.mjs';
import { isCaseClosed } from './case-status.mjs?rev=case-1';

const fields = ['turn_id','command_id','character_id','name','text','base_state_version','submitted_at'];
const validVersion = n => Number.isSafeInteger(n) && n >= 0;
export function actionPage(value, room, offset) {
  const require = ok => { if (!ok) throw new PageError('page_protocol_invalid'); };
  require(exactKeys(value,['schema_version','session_id','items','next_offset','has_more'])
    && value.schema_version === 'player-actions-1' && value.session_id === room && Array.isArray(value.items)
    && value.items.length <= 20 && typeof value.has_more === 'boolean'
    && value.next_offset === offset + value.items.length && (!value.has_more || value.items.length > 0));
  for (const row of value.items) {
    require(exactKeys(row,fields));
    [row.turn_id,row.command_id,row.character_id].forEach(recordId);
    require(['name','text'].every(k => typeof row[k] === 'string' && row[k].trim().length > 0 && row[k].length <= 20000)
      && validVersion(row.base_state_version) && typeof row.submitted_at === 'string'
      && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}$/.test(row.submitted_at));
  }
  require(new Set(value.items.map(row=>row.command_id)).size === value.items.length);
  return structuredClone(value);
}

export class ActionLog {
  constructor() { this.items = new Map(); }
  merge(rows) {
    for (const row of rows) {
      const before = this.items.get(row.command_id);
      if (before && ['turn_id','character_id','text','base_state_version'].some(k=>before[k] !== row[k]))
        throw new PageError('page_message_conflict');
      if (!before && this.items.size >= 10000) throw new PageError('page_history_capacity');
      this.items.set(row.command_id, row);
    }
  }
}

export class ConversationSession extends EffectsSession {
  constructor(options = {}) {
    super({...options, apiFactory: options.apiFactory || ((server,fetch)=>new ReadRetryApi(server,fetch))});
    this.actionScope = null; this.actionStamp = null;
  }
  async snapshot(generation = this.generation) {
    const operation = this.operation;
    await super.snapshot(generation); this.check(generation);
    if (this.operation === operation) await this.refreshActions(generation);
  }
  async loadHistory(generation = this.generation) {
    if (this.historyStory !== this.state.story || this.state.historyMore) {
      await super.loadHistory(generation); this.check(generation); this.historyStory = this.state.story;
    }
    if (this.state.actionHistoryMore) await this.refreshActions(generation, true);
  }
  async refreshActions(generation, older = false) {
    if (this.state.phase !== 'room') return;
    const room = this.state.room.session_id;
    const scope = JSON.stringify([this.api.server,this.state.identity.user_id,room]);
    if (this.actionScope !== scope || !this.state.actions) {
      this.actionScope = scope; this.actionStamp = null; this.actionOffset = 0; this.state.actions = new ActionLog();
    }
    const stamp = JSON.stringify([this.state.room.state_version,this.state.turn?.turn_id]);
    if (!older && this.actionStamp === stamp) return;
    let offset = older ? this.actionOffset : 0;
    const loadingAll = this.actionStamp === null || older;
    try {
      for (let page = 0; page < (loadingAll ? 50 : 1); page++) {
        const value = actionPage(await this.api.request(this.api.roomPath(room) + '/actions?limit=20&offset=' + offset,
          {signal:this.roomAbort.signal}),room,offset);
        this.check(generation);
        this.state.actions.merge(value.items);
        offset = value.next_offset;
        if (loadingAll) { this.actionOffset = offset; this.state.actionHistoryMore = value.has_more; }
        if (!value.has_more) break;
      }
      this.actionStamp = stamp; this.state.actionHistoryError = null;
      if (this.state.outgoing && this.state.actions.items.has(this.state.outgoing.command_id)) this.state.outgoing = null;
      this.emit();
    } catch (error) {
      if (generation !== this.generation || error.code === 'page_cancelled') return;
      if ([401,403].includes(error.status)) throw error;
      this.state.actionHistoryError = '玩家行动记录暂时未能完整读取，点击“重新读取”恢复。'; this.emit();
    }
  }
  async send(text) {
    if (isCaseClosed(this.state)) return super.send(text);
    const retry = this.state.uncertain && this.state.connection === 'live' && !this.state.posting;
    const message = text.trim();
    if ((!canAct(this.state) && !retry) || !message || [...message].length > 8000)
      return super.send(text);
    if (retry && this.pendingText !== null && this.pendingText !== message) return super.send(text);
    const generation = this.generation;
    const name = this.state.dossier?.data?.sheet?.name || '调查员';
    const task = super.send(text);
    const command = this.saved?.command;
    if (command) {
      this.state.outgoing = {command_id:command.id, turn_id:null, character_id:command.character,
        name, text:message, base_state_version:command.version,
        submitted_at:new Date().toISOString().replace('Z','000'), status:'sending'};
      this.emit();
    }
    try {
      await task;
      if (generation !== this.generation) return;
      const outgoing = this.state.outgoing;
      if (outgoing && this.state.turn?.command_id === outgoing.command_id) {
        outgoing.turn_id = this.state.turn.turn_id; outgoing.status = 'accepted';
      }
      this.emit();
    } catch (error) {
      if (generation === this.generation && this.state.outgoing) {
        this.state.outgoing.status = this.state.uncertain ? 'uncertain' : 'failed'; this.emit();
      }
      throw error;
    }
  }
}
