/** Persist only opaque IDs, hashes and progress flags; never story or tokens. */
import { FeedError, recordId, exactKeys } from "./sse.mjs";

const blank = () => ({ schema: "feed-journal-1", cursor: null, items: [] });

function validated(state) {
  if (!exactKeys(state, ["schema", "cursor", "items"]) || state.schema !== "feed-journal-1" || !Array.isArray(state.items))
    throw new FeedError("feed_journal_corrupt");
  const ids = new Set();
  for (const item of state.items) {
    if (!exactKeys(item, ["id", "fingerprint", "handled", "confirmed"]) || ids.has(item.id)
        || !/^[a-f0-9]{64}$/.test(item.fingerprint) || typeof item.handled !== "boolean"
        || typeof item.confirmed !== "boolean" || item.confirmed && !item.handled)
      throw new FeedError("feed_journal_corrupt");
    recordId(item.id); ids.add(item.id);
  }
  if (state.cursor !== null && !state.items.some(item => item.id === state.cursor && item.confirmed))
    throw new FeedError("feed_journal_corrupt");
  return state;
}

class Journal {
  constructor(maxEntries = 10000) { this.maxEntries = maxEntries; }
  async cursor(scope) { return this.load(scope).cursor; }
  async stage(scope, id, hash) {
    const state = this.load(scope);
    let item = state.items.find(value => value.id === id);
    if (item && item.fingerprint !== hash) throw new FeedError("feed_message_identity_conflict");
    if (!item) {
      if (state.items.length >= this.maxEntries) throw new FeedError("feed_journal_capacity");
      item = { id, fingerprint: hash, handled: false, confirmed: false };
      state.items.push(item); this.save(scope, state);
    }
    return { ...item };
  }
  async handled(scope, id) {
    const state = this.load(scope), item = state.items.find(value => value.id === id);
    if (!item) throw new FeedError("feed_journal_missing_entry");
    item.handled = true; this.save(scope, state);
  }
  async confirm(scope, id) {
    const state = this.load(scope), item = state.items.find(value => value.id === id);
    if (!item?.handled) throw new FeedError("feed_not_handled");
    if (!item.confirmed) { item.confirmed = true; state.cursor = id; this.save(scope, state); }
  }
}

export class MemoryJournal extends Journal {
  constructor(options = {}) { super(options.maxEntries); this.scopes = new Map(); this.held = new Set(); }
  load(scope) { return structuredClone(this.scopes.get(scope) || blank()); }
  save(scope, value) { this.scopes.set(scope, structuredClone(value)); }
  async withLock(scope, run) {
    if (this.held.has(scope)) throw new FeedError("feed_consumer_busy");
    this.held.add(scope);
    try { return await run(); } finally { this.held.delete(scope); }
  }
}

export class StorageJournal extends Journal {
  constructor(storage, locks, options = {}) {
    super(options.maxEntries); this.storage = storage; this.locks = locks;
    if (!storage?.getItem || !storage?.setItem || !locks?.request) throw new FeedError("feed_persistence_unavailable");
  }
  key(scope) { return "coc.feed.v1:" + scope; }
  load(scope) {
    try {
      const raw = this.storage.getItem(this.key(scope));
      return raw === null ? blank() : validated(JSON.parse(raw));
    } catch (error) {
      if (error instanceof FeedError) throw error;
      throw new FeedError("feed_journal_unavailable");
    }
  }
  save(scope, value) {
    try { this.storage.setItem(this.key(scope), JSON.stringify(value)); }
    catch { throw new FeedError("feed_journal_unavailable"); }
  }
  async withLock(scope, run) {
    // ifAvailable avoids leaving a second tab silently queued as a consumer.
    // Do not combine it with signal; cancellation is checked inside the owner.
    return this.locks.request(this.key(scope), { mode: "exclusive", ifAvailable: true }, async lock => {
      if (!lock) throw new FeedError("feed_consumer_busy");
      return run();
    });
  }
}
