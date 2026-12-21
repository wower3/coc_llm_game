/** A finite, skippable presentation queue. It never rolls or mutates game state. */
import { exactKeys, recordId, canonical } from "./sse.mjs";
import { PageError } from "./api.mjs?rev=case-1";

export const resources = Object.freeze({ "archive-night": "夜雨中的墓园", "archive-interior": "门房的灯下" });
const categories = ["observation", "npc_statement", "player_hypothesis", "rule_result", "world_change", "mixed"];
const level = [null, "critical", "extreme", "hard", "regular", "failure", "fumble"];
const amount = v => Number.isSafeInteger(v) && v >= 0;
const demand = v => { if (!v) throw new PageError("presentation_invalid"); };
export function validatePresentation(value, { room, character, message }) {
  demand(exactKeys(value, ["schema_version", "session_id", "character_id", "message_id", "turn_id", "state_version", "effects"])
    && value.schema_version === "presentation-1" && value.session_id === room && value.character_id === character
    && value.message_id === message.message_id && value.turn_id === message.payload.turn_id
    && value.state_version === message.payload.state_version && Array.isArray(value.effects) && value.effects.length <= 97);
  const seen = new Set();
  for (const e of value.effects) {
    recordId(e.effect_id); demand(!seen.has(e.effect_id)); seen.add(e.effect_id);
    if (e.kind === "dice") {
      demand(exactKeys(e,["kind","effect_id","check_id","check_kind","value","level","loss"])
        && ["dice","percentile","sanity","magic_spend"].includes(e.check_kind)
        && Number.isSafeInteger(e.value) && level.includes(e.level) && (e.loss === null || amount(e.loss)));
      recordId(e.check_id);
    } else if (e.kind === "knowledge") {
      demand(exactKeys(e,["kind","effect_id","knowledge_id","category"]) && categories.includes(e.category)); recordId(e.knowledge_id);
    } else demand(e.kind === "scene" && exactKeys(e,["kind","effect_id","resource_id"]) && Object.hasOwn(resources,e.resource_id));
  }
  return structuredClone(value);
}

export class EffectQueue {
  constructor({ play, staticEffect = () => {}, onError = () => {}, capacity = 24, maxSeen = 2000 } = {}) {
    this.play = play; this.staticEffect = staticEffect; this.onError = onError; this.capacity = capacity; this.maxSeen = maxSeen;
    this.seen = new Map(); this.pending = []; this.active = null; this.reduced = false; this.epoch = 0;
  }
  add(effect, { live = false } = {}) {
    const body = canonical(effect);
    if (this.seen.has(effect.effect_id)) { if (this.seen.get(effect.effect_id) !== body) throw new PageError("presentation_conflict"); return; }
    if (this.seen.size >= this.maxSeen) throw new PageError("presentation_capacity");
    this.seen.set(effect.effect_id,body);
    // The static result is always available, even when effects are skipped or full.
    this.staticEffect(effect);
    if (live && !this.reduced && this.pending.length < this.capacity) { this.pending.push(effect); this.pump(); }
  }
  async pump() {
    if (this.active || !this.pending.length) return;
    const epoch = this.epoch, controller = new AbortController(), effect = this.pending.shift(); this.active = controller;
    try { await this.play(effect,controller.signal); } catch (error) { if (!controller.signal.aborted) this.onError(error); }
    finally { if (epoch === this.epoch) { this.active = null; void this.pump(); } }
  }
  skip() { this.pending = []; this.active?.abort(); }
  setReduced(value) { this.reduced = !!value; if (this.reduced) this.skip(); }
  clear() { this.epoch++; this.skip(); this.active = null; this.seen.clear(); }
}

export function loadPreferences(storage) {
  try {
    const raw = storage.getItem("coc.effects.preferences.1"); if (raw === null) return { muted: true, reduced: false };
    const value = JSON.parse(raw);
    if (exactKeys(value,["muted","reduced"]) && typeof value.muted === "boolean" && typeof value.reduced === "boolean") return value;
  } catch { /* Optional preferences never block receiving authoritative results. */ }
  return { muted: true, reduced: false };
}
export function savePreferences(storage,value) {
  try { storage.setItem("coc.effects.preferences.1",JSON.stringify({muted:!!value.muted,reduced:!!value.reduced})); return true; }
  catch { return false; }
}
