/** Formal page requests. Secrets stay in memory; response bodies never become error text. */
import { exactKeys, recordId } from "./sse.mjs";

export class PageError extends Error {
  constructor(code, status = 0) { super(code); this.code = code; this.status = status; }
}
const demand = test => { if (!test) throw new PageError("page_protocol_invalid"); };
const version = value => Number.isSafeInteger(value) && value >= 0;
export const segment = value => encodeURIComponent(recordId(value));

export function serverOrigin(value) {
  let url;
  try { url = new URL(value); } catch { throw new PageError("page_server_invalid"); }
  demand(["http:", "https:"].includes(url.protocol) && !url.username && !url.password
    && url.pathname === "/" && !url.search && !url.hash);
  return url.origin;
}

export function roomView(value, room) {
  demand(exactKeys(value, ["session_id", "scenario_id", "scenario_version", "rules_version", "state_version"]));
  demand(value.session_id === room && version(value.state_version));
  [value.session_id, value.scenario_id, value.scenario_version, value.rules_version].forEach(recordId);
  return value;
}

export function turnView(value, character) {
  const keys = ["turn_id", "command_id", "character_id", "status", "revision", "base_state_version",
    "result_state_version", "pending", "processing"];
  const hasRolls = value !== null && typeof value === "object" && Object.hasOwn(value, "public_rolls");
  const hasContinuation = value !== null && typeof value === "object" && Object.hasOwn(value, "continuation");
  demand(exactKeys(value, [...keys, ...(hasRolls ? ["public_rolls"] : []), ...(hasContinuation ? ["continuation"] : [])]));
  [value.turn_id, value.command_id, value.character_id].forEach(recordId);
  demand(value.character_id === character && ["accepted", "processing", "waiting_input", "ready", "completed", "cancelled"].includes(value.status)
    && version(value.revision) && version(value.base_state_version)
    && (value.status === "completed" ? version(value.result_state_version) && value.result_state_version >= value.base_state_version : value.result_state_version === null));
  demand(exactKeys(value.processing, ["director", "narration", "publication", "needs_attention"])
    && typeof value.processing.needs_attention === "boolean");
  for (const key of ["director", "narration", "publication"])
    demand(["not_queued", "queued", "running", "waiting", "succeeded", "failed", "cancelled"].includes(value.processing[key]));
  demand((value.status === "waiting_input") === (value.pending !== null));
  if (hasContinuation) {
    const offer = value.continuation;
    demand(exactKeys(offer, ["kind", "job_revision"]) && version(offer.job_revision)
      && ["director", "narration", "publication"].includes(offer.kind)
      && value.processing[offer.kind] === "failed" && value.processing.needs_attention && value.pending === null
      && (offer.kind === "director" ? value.status === "ready" : value.status === "completed"));
  }
  if (value.pending) {
    const hasRequired = Object.hasOwn(value.pending, "required");
    demand(exactKeys(value.pending, ["request_id", "prompt", "expected_state_version", "expires_at", ...(hasRequired ? ["required"] : [])]));
    demand(!hasRequired || typeof value.pending.required === "boolean");
    recordId(value.pending.request_id);
    demand(typeof value.pending.prompt === "string" && value.pending.prompt.trim().length > 0
      && value.pending.prompt.length <= 20000 && version(value.pending.expected_state_version)
      && value.pending.expected_state_version === value.base_state_version && version(value.pending.expires_at));
  }
  if (hasRolls) {
    demand(Array.isArray(value.public_rolls) && value.public_rolls.length <= 512);
    for (const roll of value.public_rolls) {
      demand(exactKeys(roll, ["roll_id", "label", "value", "passed", "level", "loss"]));
      recordId(roll.roll_id);
      demand(typeof roll.label === "string" && roll.label.length > 0 && roll.label.length <= 300
        && Number.isSafeInteger(roll.value) && (roll.passed === null || typeof roll.passed === "boolean")
        && [null, "critical", "extreme", "hard", "regular", "failure", "fumble"].includes(roll.level)
        && (roll.loss === null || version(roll.loss)));
    }
  }
  return value;
}

export function visibleMessage(value, wire = false) {
  demand(exactKeys(value, wire ? ["message_id", "event", "payload", "receipt_token", "reception"] : ["message_id", "event", "payload"]));
  recordId(value.message_id);
  demand(value.event === "narration" && exactKeys(value.payload, ["schema_version", "turn_id", "state_version", "text"]));
  const p = value.payload;
  recordId(p.turn_id);
  demand(p.schema_version === "narration-message-1" && version(p.state_version)
    && typeof p.text === "string" && p.text.length > 0 && [...p.text].length <= 20000);
  if (wire) demand(value.reception === "acknowledged" ? value.receipt_token === null
    : value.reception === "awaiting_ack" && typeof value.receipt_token === "string" && value.receipt_token.length >= 32 && value.receipt_token.length <= 128);
  return { message_id: value.message_id, event: "narration", payload: { schema_version: p.schema_version, turn_id: p.turn_id, state_version: p.state_version, text: p.text } };
}

export class RuntimeApi {
  constructor(server, fetchImpl = globalThis.fetch, timeoutMs = 15000) {
    this.server = serverOrigin(server); this.fetch = fetchImpl.bind(globalThis); this.token = null; this.epoch = 0; this.timeoutMs = timeoutMs;
  }
  clear() { this.token = null; this.epoch++; }
  async request(path, { method = "GET", body, signal, anonymous = false, timeoutMs = this.timeoutMs } = {}) {
    const controller = new AbortController(), epoch = this.epoch, token = this.token;
    if (!anonymous && !token) throw new PageError("page_auth_required", 401);
    const abort = () => controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    const timer = setTimeout(abort, timeoutMs);
    const check = () => {
      if (signal?.aborted || this.epoch !== epoch || this.token !== token) throw new PageError("page_cancelled");
    };
    try {
      check();
      const response = await this.fetch(this.server + "/runtime" + path, {
        method, redirect: "error", credentials: "omit", cache: "no-store", signal: controller.signal,
        headers: { Accept: "application/json", ...(!anonymous ? { Authorization: "Bearer " + token } : {}),
          ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      check();
      if (!response.ok) {
        let code = "page_request_failed";
        const allowed = ["authentication_required", "access_denied", "access_conflict", "room_busy", "case_closed", "confirmation_expired", "state_not_initialized", "invalid_request", "service_unavailable"];
        try { const value = await response.json(); if (exactKeys(value, ["error"]) && allowed.includes(value.error)) code = value.error; } catch { /* Never echo rejected bodies. */ }
        check(); throw new PageError(code, response.status);
      }
      if (response.status === 204) return null;
      if (response.headers.get("content-type")?.split(";", 1)[0].trim() !== "application/json") throw new PageError("page_protocol_invalid");
      let result;
      try { result = await response.json(); } catch { throw new PageError("page_response_incomplete"); }
      check(); return result;
    } catch (error) {
      check();
      if (error instanceof PageError) throw error;
      throw new PageError("page_network_interrupted");
    } finally { clearTimeout(timer); signal?.removeEventListener("abort", abort); }
  }
  async login(login, password, signal) {
    this.clear();
    const value = await this.request("/auth/login", { method: "POST", body: { login, password }, signal, anonymous: true });
    return this.acceptGrant(value);
  }
  async loginPlaytest(signal) {
    this.clear();
    const value = await this.request("/auth/playtest", { method: "POST", signal, anonymous: true });
    return this.acceptGrant(value);
  }
  acceptGrant(value) {
    demand(exactKeys(value, ["access_token", "token_type", "user_id", "expires_at"]) && value.token_type === "bearer"
      && typeof value.access_token === "string" && value.access_token.length >= 32 && value.access_token.length <= 512 && version(value.expires_at));
    recordId(value.user_id); this.token = value.access_token; this.epoch++;
    return { user_id: value.user_id };
  }
  async me(signal) {
    const value = await this.request("/auth/me", { signal });
    demand(exactKeys(value, ["user_id"])); recordId(value.user_id); return value;
  }
  roomPath(room) { return "/sessions/" + segment(room); }
  actorPath(room, character) { return this.roomPath(room) + "/characters/" + segment(character); }
  async room(room, signal) { return roomView(await this.request(this.roomPath(room), { signal }), room); }
  async characters(room, user, signal) {
    const values = await this.request(this.roomPath(room) + "/characters", { signal });
    demand(Array.isArray(values) && values.length <= 100);
    const seen = new Set();
    for (const value of values) {
      demand(exactKeys(value, ["session_id", "character_id", "controller_user_id"]) && value.session_id === room && value.controller_user_id === user);
      recordId(value.character_id); demand(!seen.has(value.character_id)); seen.add(value.character_id);
    }
    return values;
  }
  async members(room, signal) {
    const values = await this.request(this.roomPath(room) + "/members", { signal });
    demand(Array.isArray(values) && values.length <= 100);
    for (const value of values) demand(exactKeys(value, ["session_id", "user_id", "role", "active"])
      && value.session_id === room && ["owner", "player"].includes(value.role) && value.active === true && !!recordId(value.user_id));
    return values;
  }
  async opening(room, signal) {
    const value = await this.request(this.roomPath(room) + "/opening", { signal });
    demand(exactKeys(value, ["session_id", "initialized", "current_state_version", "initial_state_version"])
      && value.session_id === room && typeof value.initialized === "boolean" && version(value.current_state_version)
      && (value.initialized ? version(value.initial_state_version) : value.initial_state_version === null));
    return value;
  }
  async current(room, character, signal) {
    const value = await this.request(this.actorPath(room, character) + "/turn", { signal });
    demand(exactKeys(value, ["busy", "turn"]) && typeof value.busy === "boolean" && (value.turn === null || value.busy));
    if (value.turn !== null) turnView(value.turn, character);
    return value;
  }
  async command(room, character, id, signal) {
    const value = await this.request(this.actorPath(room, character) + "/commands/" + segment(id), { signal });
    if (value !== null) { turnView(value, character); demand(value.command_id === id); }
    return value;
  }
  async turn(room, character, id, signal) {
    const value = turnView(await this.request(this.roomPath(room) + "/turns/" + segment(id), { signal }), character);
    demand(value.turn_id === id); return value;
  }
  async submit(room, character, body, signal) {
    const value = turnView(await this.request(this.actorPath(room, character) + "/commands", { method: "POST", body, signal }), character);
    demand(value.command_id === body.command_id && value.base_state_version === body.expected_state_version); return value;
  }
  async continueTurn(room, character, turn, body, signal) {
    const value = turnView(await this.request(this.roomPath(room) + "/turns/" + segment(turn) + "/continue", { method: "POST", body, signal }), character);
    demand(value.turn_id === turn); return value;
  }
  async respond(room, character, turn, body, signal) {
    const value = turnView(await this.request(this.roomPath(room) + "/turns/" + segment(turn) + "/confirmations", { method: "POST", body, signal }), character);
    demand(value.turn_id === turn); return value;
  }
  async history(room, cursor, signal) {
    const query = new URLSearchParams({ limit: "20", ...(cursor ? { after_id: cursor } : {}) });
    const value = await this.request(this.roomPath(room) + "/feed?" + query, { signal });
    demand(exactKeys(value, ["schema_version", "items", "cursor", "has_more"]) && value.schema_version === "feed-page-1"
      && Array.isArray(value.items) && value.items.length <= 20 && typeof value.has_more === "boolean");
    const items = value.items.map(item => visibleMessage(item, true));
    demand(value.cursor === (items.length ? items.at(-1).message_id : cursor) && (!value.has_more || items.length > 0 && value.cursor !== cursor));
    return { items, cursor: value.cursor, has_more: value.has_more };
  }
}
