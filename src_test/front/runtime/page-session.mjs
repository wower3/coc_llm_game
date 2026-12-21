/** Page coordination is about authority, delivery and UI state, never plot selection. */
import { FeedClient, StorageJournal, MemoryJournal } from "./client.mjs?rev=d003-2";
import { exactKeys, fingerprint, recordId } from "./sse.mjs";
import { PageError, RuntimeApi, visibleMessage } from "./api.mjs?rev=case-1";
import { isCaseClosed } from './case-status.mjs?rev=case-1';

const blankMeta = () => ({ character: null, turn: null, command: null, reply: null });
const validVersion = value => Number.isSafeInteger(value) && value >= 0;
function validateMeta(value) {
  if (!exactKeys(value, ["character", "turn", "command", "reply"])) throw new PageError("page_metadata_invalid");
  for (const key of ["character", "turn"]) if (value[key] !== null) recordId(value[key]);
  if (value.command !== null) {
    if (!exactKeys(value.command, ["id", "version", "character"]) || !validVersion(value.command.version)) throw new PageError("page_metadata_invalid");
    recordId(value.command.id); recordId(value.command.character);
    if (value.command.character !== value.character) throw new PageError("page_metadata_invalid");
  }
  if (value.reply !== null) {
    if (!exactKeys(value.reply, ["request_id", "turn_id", "decision", "expected_state_version"])
      || !["confirm", "cancel"].includes(value.reply.decision) || !validVersion(value.reply.expected_state_version)) throw new PageError("page_metadata_invalid");
    recordId(value.reply.request_id); recordId(value.reply.turn_id);
    if (value.reply.turn_id !== value.turn) throw new PageError("page_metadata_invalid");
  }
  return value;
}

export class PageMetadata {
  constructor(storage, scope) { this.storage = storage; this.key = "coc.page.v1:" + scope; }
  load() {
    try { const raw = this.storage.getItem(this.key); return raw === null ? blankMeta() : validateMeta(JSON.parse(raw)); }
    catch { throw new PageError("page_metadata_unavailable"); }
  }
  save(value) {
    validateMeta(value);
    try { this.storage.setItem(this.key, JSON.stringify(value)); }
    catch { throw new PageError("page_metadata_unavailable"); }
    return value;
  }
}

export class StoryLog {
  constructor() { this.items = new Map(); }
  upsert(value) {
    const message = visibleMessage(value), before = this.items.get(message.message_id);
    if (before && JSON.stringify(before) !== JSON.stringify(message)) throw new PageError("page_message_conflict");
    if (!before && this.items.size >= 10000) throw new PageError("page_history_capacity");
    this.items.set(message.message_id, message);
  }
}

const empty = () => ({ phase: "signed_out", loading: false, posting: false, identity: null, room: null,
  controls: [], members: [], character: null, initialized: false, occupied: false, turn: null,
  connection: "idle", error: null, historyMore: false, uncertain: false, reply: null, lastAction: null, caseStatus: null, story: new StoryLog() });

export function turnLabel(state, now = Date.now() / 1000) {
  if (isCaseClosed(state) && !state.turn?.processing.needs_attention) return state.caseStatus.status === 'closing'
    ? '调查已进入收尾，结局记录仍会继续送达。' : '本次调查已结案，可以回看记录与资料。';
  if (!state.initialized) return "房间尚未完成开局准备，请房主先确认开局。";
  if (!state.character) return "你还没有可操作的调查员，请联系房主分配。";
  if (state.uncertain) return "上次行动的接收结果尚未确认。请先重新读取，或重试原行动。";
  if (state.turn?.pending) return state.turn.pending.required ? "有一项已触发的必需判定，等待你掷骰。"
    : state.turn.pending.expires_at <= now ? "这次确认已过期，请联系房主处理。" : "守密人需要你的确认。";
  if (state.turn?.processing.needs_attention) return canOfferContinuation(state)
    ? "本次处理已暂停。可以继续处理，接着完成这一回合。"
    : "本次处理已暂停，请联系房主检查；可以重新读取状态。";
  if (state.occupied) return state.turn ? "等待守密人回应……" : "房间正在处理其他调查员的行动。";
  if (state.turn?.status === "completed" && state.turn.processing.publication !== "succeeded") return "回应正在送达，正在核对接收状态。";
  if (state.turn?.status === "cancelled") return "上一回合已停止。你可以描述新的行动。";
  return "轮到你了。你想怎样继续调查？";
}

export function canAct(state) {
  return !isCaseClosed(state) && state.phase === "room" && state.connection === "live" && !state.loading && !state.posting
    && !state.historyMore && state.initialized && !!state.character && !state.occupied && !state.uncertain
    && !state.turn?.pending && !state.turn?.processing.needs_attention
    && !(state.turn?.status === "completed" && state.turn.processing.publication !== "succeeded");
}

export function canOfferContinuation(state) {
  return state.phase === "room" && !!state.turn?.continuation && !state.turn.pending
    && (!isCaseClosed(state) || state.turn.continuation.kind === 'narration')
    && state.members.some(member => member.user_id === state.identity?.user_id && member.active && member.role === "owner");
}

export function canContinue(state) {
  return canOfferContinuation(state) && state.connection === "live" && !state.loading && !state.posting
    && !state.uncertain && !state.reply;
}

export class PageSession {
  constructor({ storage, locks, changed = () => {}, fetchImpl = globalThis.fetch, watch = true,
    feedFactory = options => new FeedClient(options), pollMs = 2000, maxPolls = 300,
    apiFactory = (server,fetch) => new RuntimeApi(server,fetch) } = {}) {
    this.storage = storage; this.locks = locks; this.changed = changed; this.fetch = fetchImpl;
    this.watch = watch; this.feedFactory = feedFactory; this.pollMs = pollMs; this.maxPolls = maxPolls;
    this.apiFactory = apiFactory;
    this.state = empty(); this.generation = 0; this.operation = 0; this.pendingText = null;
  }
  emit() { this.changed(this.state); }
  check(generation) {
    if (this.generation !== generation || this.roomAbort?.signal.aborted) throw new PageError("page_cancelled");
  }
  stop() { this.generation++; this.roomAbort?.abort(); this.roomAbort = null; }
  fail(error) {
    if (["page_cancelled", "feed_cancelled"].includes(error?.code)) return;
    if (error?.code === 'case_closed') {
      this.state.error = 'case_closed'; this.state.posting = false; this.emit(); return;
    }
    if ([401, 403].includes(error?.status) || error?.code === "feed_access_denied") {
      const signingIn = this.state.phase === "signed_out" && !this.state.identity;
      this.clear(); this.state.error = signingIn ? "page_login_failed" : "page_access_lost";
    } else {
      this.stop(); this.state.connection = "stopped"; this.state.loading = false; this.state.posting = false;
      this.state.error = error?.code || "page_request_failed";
    }
    this.emit();
  }
  async attempt(action) { try { await action(); return true; } catch (error) { this.fail(error); return false; } }
  clear() {
    this.stop(); this.authAbort?.abort(); this.api?.clear(); this.pendingText = null;
    this.meta = null; this.state = empty(); this.emit();
  }
  async login({ server, login, password, memory = false, useDefaultAccount = false }) {
    this.clear(); this.authAbort = new AbortController(); const authAbort = this.authAbort;
    const api = this.apiFactory(server, this.fetch); this.api = api;
    this.state.loading = true; this.emit();
    const identity = useDefaultAccount ? await api.loginPlaytest(authAbort.signal)
      : await api.login(login.trim(), password, authAbort.signal);
    if (this.api !== api || authAbort.signal.aborted) throw new PageError("page_cancelled");
    const data = new Map();
    this.pageStorage = memory ? { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) } : this.storage;
    this.feedJournal = memory ? new MemoryJournal() : new StorageJournal(this.storage, this.locks);
    this.state = { ...empty(), identity, phase: "lobby" }; this.emit();
  }
  async logout() {
    const api = this.api, authAbort = this.authAbort;
    // Local content is removed immediately even if the network cannot revoke the token.
    this.stop(); this.state = empty(); this.pendingText = null; this.emit();
    try { if (api?.token) await api.request("/auth/logout", { method: "POST" }); }
    finally { api?.clear(); authAbort?.abort(); if (this.api === api) this.meta = null; }
  }
  leave() {
    this.stop(); this.pendingText = null; this.meta = null;
    this.state = { ...empty(), identity: this.state.identity, phase: "lobby" }; this.emit();
  }
  async readRoom(room,user,signal) {
    return Promise.all([this.api.room(room,signal),this.api.characters(room,user,signal),this.api.members(room,signal),this.api.opening(room,signal)]);
  }
  async enter(room, preferred = null) {
    recordId(room); this.stop(); this.roomAbort = new AbortController();
    const generation = this.generation, signal = this.roomAbort.signal, user = this.state.identity?.user_id;
    if (!user) throw new PageError("page_auth_required", 401);
    // Clear old room text before any new authority lookup.
    this.state = { ...empty(), phase: "lobby", identity: this.state.identity, loading: true }; this.emit();
    const me = await this.api.me(signal); this.check(generation);
    if (me.user_id !== user) throw new PageError("page_access_lost", 401);
    const scope = await fingerprint([this.api.server + "/runtime/", user, room]); this.check(generation);
    this.meta = new PageMetadata(this.pageStorage, scope); this.saved = this.meta.load();
    if (this.pendingScope !== this.meta.key) this.pendingText = null;
    this.pendingScope = this.meta.key;
    const [session, controls, members, opening, caseStatus = null] = await this.readRoom(room,user,signal); this.check(generation);
    const character = [preferred, this.saved.character, controls[0]?.character_id].find(id => controls.some(value => value.character_id === id)) ?? null;
    // Pending identity must not silently switch to a different actor.
    if ((this.saved.command || this.saved.reply) && this.saved.character !== character) throw new PageError("page_access_lost", 403);
    if (this.saved.character !== character) this.saved = this.meta.save({ ...blankMeta(), character });
    this.state = { ...empty(), phase: "room", identity: this.state.identity, room: session, controls, members,
      character, initialized: opening.initialized, caseStatus, loading: true, connection: "connecting" };
    this.emit();
    await this.snapshot(generation);
    this.historyCursor = null;
    await this.loadHistory(generation);
  }
  async readCurrent(room, character, signal) {
    return Promise.all([this.api.room(room, signal), character ? this.api.current(room, character, signal) : Promise.resolve({ busy: false, turn: null })]);
  }
  async snapshot(generation = this.generation) {
    this.check(generation);
    const operation = this.operation;
    const room = this.state.room.session_id, character = this.state.character, signal = this.roomAbort.signal;
    const [session, current, caseStatus = null] = await this.readCurrent(room, character, signal);
    this.check(generation);
    if (operation !== this.operation) return;
    let turn = current.turn;
    if (this.saved.command) {
      const recovered = await this.api.command(room, character, this.saved.command.id, signal); this.check(generation);
      if (operation !== this.operation) return;
      if (recovered) { this.adopt(recovered); if (!turn) turn = recovered; }
      else if (isCaseClosed({caseStatus})) {
        this.saved = this.meta.save({...this.saved, command:null}); this.pendingText = null;
      }
    }
    if (!turn && this.saved.turn && character) {
      turn = await this.api.turn(room, character, this.saved.turn, signal); this.check(generation);
      if (operation !== this.operation) return;
    }
    if (turn) this.adopt(turn);
    if (this.saved.reply && turn && turn.pending?.request_id !== this.saved.reply.request_id)
      this.saved = this.meta.save({ ...this.saved, reply: null });
    this.state.room = session; this.state.occupied = current.busy; this.state.turn = turn; this.state.caseStatus = caseStatus;
    this.state.uncertain = this.saved.command !== null; this.state.reply = this.saved.reply;
    this.emit();
  }
  adopt(turn) {
    const matched = this.saved.command?.id === turn.command_id;
    this.saved = this.meta.save({ ...this.saved, turn: turn.turn_id,
      command: matched ? null : this.saved.command,
      reply: this.saved.reply?.turn_id === turn.turn_id ? this.saved.reply : null });
    if (matched && this.pendingText !== null) this.state.lastAction = this.pendingText;
    this.state.turn = turn; this.state.uncertain = this.saved.command !== null;
  }
  async loadHistory(generation = this.generation) {
    this.check(generation); this.state.loading = true; this.emit();
    for (let page = 0; page < 50; page++) {
      const batch = await this.readHistory(this.state.room.session_id, this.historyCursor, this.roomAbort.signal);
      this.check(generation);
      for (const message of batch.items) this.state.story.upsert(message);
      this.historyCursor = batch.cursor; this.state.historyMore = batch.has_more;
      if (!batch.has_more) break;
    }
    this.state.loading = false; this.emit();
    if (!this.state.historyMore) this.startWatch(generation);
  }
  async readHistory(room,cursor,signal) { return this.api.history(room,cursor,signal); }
  startWatch(generation) {
    this.check(generation);
    if (!this.watch) { this.state.connection = "live"; this.emit(); return; }
    const signal = this.roomAbort.signal;
    const underlying = this.feedJournal;
    const journal = Object.fromEntries(["cursor", "stage", "handled", "confirm"].map(key => [key, (...args) => underlying[key](...args)]));
    journal.withLock = (scope, run) => underlying.withLock(scope, async () => {
      this.check(generation); this.state.connection = "live"; this.emit(); return run();
    });
    const feed = this.feedFactory({ server: this.api.server, sessionId: this.state.room.session_id,
      tokenProvider: () => this.api.token, journal, fetchImpl: this.fetch,
      consume: message => { this.check(generation); this.state.story.upsert(message); this.emit(); },
    });
    this.feedTask = feed.run({ watch: true, maxBatches: this.maxPolls, maxRetries: 3, pollSeconds: 2, signal })
      .then(() => { if (this.generation === generation) this.fail(new PageError("page_connection_window_ended")); })
      .catch(error => { if (this.generation === generation) this.fail(error); });
    this.pollTask = this.poll(generation).catch(error => { if (this.generation === generation) this.fail(error); });
  }
  async poll(generation) {
    for (let i = 0; i < this.maxPolls; i++) {
      await this.pause(this.roomAbort.signal); this.check(generation);
      if (!this.state.posting) await this.snapshot(generation);
    }
    this.fail(new PageError("page_connection_window_ended"));
  }
  pause(signal) {
    return new Promise((resolve, reject) => {
      const done = () => { signal.removeEventListener("abort", abort); resolve(); };
      const timer = setTimeout(done, this.pollMs);
      const abort = () => { clearTimeout(timer); signal.removeEventListener("abort", abort); reject(new PageError("page_cancelled")); };
      signal.addEventListener("abort", abort, { once: true }); if (signal.aborted) abort();
    });
  }
  async changeCharacter(character) {
    if (this.state.posting || this.state.uncertain || this.state.occupied || this.saved.reply) throw new PageError("page_actor_busy");
    if (!this.state.controls.some(value => value.character_id === character)) throw new PageError("page_access_lost", 403);
    await this.enter(this.state.room.session_id, character);
  }
  async send(text) {
    if (isCaseClosed(this.state)) throw new PageError('case_closed', 409);
    const retry = this.state.uncertain && this.state.connection === "live" && !this.state.posting;
    if (!canAct(this.state) && !retry) throw new PageError("page_action_unavailable");
    const message = text.trim();
    if (!message || [...message].length > 8000) throw new PageError("page_action_invalid");
    if (retry && this.pendingText !== null && this.pendingText !== message) throw new PageError("page_retry_changed");
    const generation = this.generation, room = this.state.room.session_id, character = this.state.character, signal = this.roomAbort.signal;
    this.operation++;
    this.state.posting = true; this.state.error = null; this.emit();
    try {
      if (retry) {
        const found = await this.api.command(room, character, this.saved.command.id, signal); this.check(generation);
        if (found) { this.adopt(found); await this.snapshot(generation); return; }
      } else {
        if (!globalThis.crypto?.randomUUID) throw new PageError("page_crypto_unavailable");
        this.saved = this.meta.save({ ...this.saved, command: { id: "web-" + crypto.randomUUID(), version: this.state.room.state_version, character } });
      }
      this.pendingText = message; this.state.uncertain = true;
      const command = this.saved.command;
      let turn;
      try { turn = await this.api.submit(room, character, { command_id: command.id, expected_state_version: command.version, message }, signal); }
      catch (error) {
        // A concrete server rejection can be retired only after an ownership-checked lookup.
        if ([404, 409, 422].includes(error.status)) {
          const found = await this.api.command(room, character, command.id, signal); this.check(generation);
          if (found) { this.adopt(found); await this.snapshot(generation); return; }
          this.saved = this.meta.save({ ...this.saved, command: null }); this.state.uncertain = false;
          if (error.code === 'case_closed') await this.snapshot(generation);
        }
        throw error;
      }
      this.check(generation); this.adopt(turn); this.pendingText = null;
      await this.snapshot(generation);
    } finally { if (this.generation === generation) { this.state.posting = false; this.emit(); } }
  }
  async continueTurn() {
    if (!canContinue(this.state)) throw new PageError("page_action_unavailable");
    const generation = this.generation, turn = this.state.turn;
    const body = { kind: turn.continuation.kind, expected_revision: turn.revision,
      expected_job_revision: turn.continuation.job_revision };
    this.operation++;
    this.state.posting = true; this.state.error = null; this.emit();
    try {
      const result = await this.api.continueTurn(this.state.room.session_id, this.state.character,
        turn.turn_id, body, this.roomAbort.signal);
      this.check(generation); this.adopt(result);
      await this.snapshot(generation);
    } finally { if (this.generation === generation) { this.state.posting = false; this.emit(); } }
  }
  async respond(decision) {
    const pending = this.state.turn?.pending;
    if (!pending || !["confirm", "cancel"].includes(decision) || this.state.posting || this.state.connection !== "live"
      || pending.required && decision === "cancel"
      || !pending.required && pending.expires_at <= Date.now() / 1000) throw new PageError("page_confirmation_unavailable");
    if (this.saved.reply && (this.saved.reply.request_id !== pending.request_id || this.saved.reply.decision !== decision)) throw new PageError("page_confirmation_locked");
    const generation = this.generation, turnId = this.state.turn.turn_id;
    this.operation++;
    const reply = { request_id: pending.request_id, turn_id: turnId, decision, expected_state_version: pending.expected_state_version };
    this.saved = this.meta.save({ ...this.saved, reply }); this.state.reply = reply;
    this.state.posting = true; this.state.error = null; this.emit();
    try {
      const { turn_id, ...body } = reply;
      const turn = await this.api.respond(this.state.room.session_id, this.state.character, turnId, body, this.roomAbort.signal);
      this.check(generation); this.adopt(turn);
      this.saved = this.meta.save({ ...this.saved, reply: null }); this.state.reply = null;
      await this.snapshot(generation);
    } finally { if (this.generation === generation) { this.state.posting = false; this.emit(); } }
  }
}
