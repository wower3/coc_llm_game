/** Formal feed transport only. No DOM, model calls, cached prose or plot routing. */
import { FeedError, SSEDecoder, recordId, exactKeys, fingerprint } from "./sse.mjs";
import { MemoryJournal } from "./journal.mjs";

export { FeedError, MemoryJournal };
export { StorageJournal } from "./journal.mjs";

function origin(server) {
  let value;
  try { value = new URL(server); } catch { throw new FeedError("feed_server_invalid"); }
  if (!["http:", "https:"].includes(value.protocol) || value.username || value.password
      || value.pathname !== "/" || value.search || value.hash) throw new FeedError("feed_server_invalid");
  return value.origin;
}

function parsed(value) {
  try { return JSON.parse(value); } catch { throw new FeedError("feed_protocol_invalid"); }
}

function messageOf(frame) {
  const value = parsed(frame.data);
  if (!exactKeys(value, ["message_id", "event", "payload", "receipt_token", "reception"])
      || value.event !== "narration" || !frame.explicitId || recordId(value.message_id) !== frame.id
      || !exactKeys(value.payload, ["schema_version", "turn_id", "state_version", "text"])
      || value.payload.schema_version !== "narration-message-1" || !Number.isSafeInteger(value.payload.state_version)
      || value.payload.state_version < 0 || typeof value.payload.text !== "string"
      || !value.payload.text.length || [...value.payload.text].length > 20000
      || !["awaiting_ack", "acknowledged"].includes(value.reception)
      || value.reception === "awaiting_ack" && (typeof value.receipt_token !== "string" || value.receipt_token.length < 32 || value.receipt_token.length > 128)
      || value.reception === "acknowledged" && value.receipt_token !== null)
    throw new FeedError("feed_protocol_invalid");
  recordId(value.payload.turn_id);
  return value;
}

export class FeedClient {
  constructor({ server, sessionId, tokenProvider, consume, journal = new MemoryJournal(), fetchImpl = globalThis.fetch,
    timeoutMs = 15000, sleep = null }) {
    this.server = origin(server); this.room = recordId(sessionId); this.tokenProvider = tokenProvider;
    if (typeof tokenProvider !== "function" || typeof consume !== "function" || typeof fetchImpl !== "function"
        || !Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 60000) throw new FeedError("feed_policy_invalid");
    this.consume = consume; this.journal = journal; this.fetch = fetchImpl.bind(globalThis); this.timeoutMs = timeoutMs;
    this.path = this.server + "/runtime/sessions/" + encodeURIComponent(this.room);
    this.active = false; this.sleepImpl = sleep;
  }
  check() {
    if (this.signal?.aborted) throw new FeedError("feed_cancelled");
    if (this.tokenProvider() !== this.token) throw new FeedError("feed_identity_changed");
  }
  status(response) {
    if ([401, 403].includes(response.status)) throw new FeedError("feed_access_denied");
    if ([429, 500, 502, 503, 504].includes(response.status)) throw new FeedError("feed_service_unavailable", true);
    if (response.status !== 200) throw new FeedError("feed_request_rejected");
  }
  async request(url, options = {}) {
    this.check();
    const controller = new AbortController();
    const abort = () => controller.abort();
    this.signal?.addEventListener("abort", abort, { once: true });
    const timer = setTimeout(abort, this.timeoutMs);
    const release = () => { clearTimeout(timer); this.signal?.removeEventListener("abort", abort); };
    let response;
    try {
      response = await this.fetch(url, { ...options, redirect: "error", credentials: "omit", cache: "no-store",
        headers: { ...options.headers, Authorization: "Bearer " + this.token }, signal: controller.signal });
      this.status(response);
      return { response, release };
    } catch (error) {
      try { await response?.body?.cancel(); } catch { /* No rejected response body reaches consumers. */ }
      release(); this.check();
      if (error instanceof FeedError) throw error;
      throw new FeedError("feed_network_interrupted", true);
    }
  }
  async json(url, options = {}) {
    const { response, release } = await this.request(url, options);
    try { return await response.json(); }
    catch (error) { this.check(); throw new FeedError("feed_response_incomplete", true); }
    finally { release(); }
  }
  async pause(seconds) {
    this.check();
    if (this.sleepImpl) { await this.sleepImpl(seconds); this.check(); return; }
    await new Promise((resolve, reject) => {
      const done = () => { clearTimeout(timer); this.signal?.removeEventListener("abort", aborted); resolve(); };
      const aborted = () => { clearTimeout(timer); this.signal?.removeEventListener("abort", aborted); reject(new FeedError("feed_cancelled")); };
      const timer = setTimeout(done, seconds * 1000);
      this.signal?.addEventListener("abort", aborted, { once: true });
      if (this.signal?.aborted) aborted();
    });
    this.check();
  }
  async accept(frame, scope) {
    const message = messageOf(frame);
    const clean = { message_id: message.message_id, event: "narration", payload: message.payload };
    const state = await this.journal.stage(scope, message.message_id, await fingerprint(clean));
    if (!state.handled) {
      this.check();
      try { if (await this.consume(clean) === false) throw new FeedError("feed_consumer_failed"); }
      catch { throw new FeedError("feed_consumer_failed"); }
      await this.journal.handled(scope, message.message_id); this.delivered++;
    }
    this.check();
    if (message.reception === "awaiting_ack") {
      const acknowledged = await this.json(this.path + "/feed/" + encodeURIComponent(message.message_id) + "/ack",
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ receipt_token: message.receipt_token }) });
      if (!exactKeys(acknowledged, ["message_id", "reception"]) || acknowledged.message_id !== message.message_id || acknowledged.reception !== "acknowledged")
        throw new FeedError("feed_protocol_invalid");
    }
    await this.journal.confirm(scope, message.message_id);
    return message.message_id;
  }
  async batch(scope, limit) {
    const cursor = await this.journal.cursor(scope);
    const headers = { Accept: "text/event-stream" };
    if (cursor) headers["Last-Event-ID"] = recordId(cursor);
    const { response, release } = await this.request(this.path + "/events?limit=" + limit, { headers });
    let reader;
    try {
      if (response.headers.get("content-type")?.split(";", 1)[0].trim() !== "text/event-stream" || !response.body)
        throw new FeedError("feed_content_type_invalid");
      reader = response.body.getReader();
      const decoder = new SSEDecoder();
      let end = null, lastId = cursor;
      const frames = async values => {
        for (const frame of values) {
          this.check();
          if (end !== null) throw new FeedError("feed_after_end");
          if (frame.event === "narration") lastId = await this.accept(frame, scope);
          else if (frame.event === "feed.end") {
            const value = parsed(frame.data);
            if (!exactKeys(value, ["cursor", "has_more"]) || typeof value.has_more !== "boolean"
                || value.cursor !== lastId || value.has_more && lastId === cursor) throw new FeedError("feed_protocol_invalid");
            end = value;
          } else if (frame.event === "feed.closed") throw new FeedError("feed_access_denied");
          else if (frame.event === "feed.error") throw new FeedError("feed_service_unavailable", true);
          else throw new FeedError("feed_event_unknown");
        }
      };
      while (true) {
        this.check();
        let chunk;
        try { chunk = await reader.read(); } catch { this.check(); throw new FeedError("feed_network_interrupted", true); }
        if (chunk.done) { await frames(decoder.push(new Uint8Array(), true)); break; }
        await frames(decoder.push(chunk.value));
      }
      if (!end) throw new FeedError("feed_stream_incomplete", true);
      return end.has_more;
    } finally {
      try { await reader?.cancel(); } catch { /* Closing a broken response cannot replace its original error. */ }
      release();
    }
  }
  async run({ watch = false, maxBatches = 50, maxRetries = 3, pollSeconds = 1, limit = 6, signal } = {}) {
    if (this.active) throw new FeedError("feed_consumer_busy");
    if (!Number.isInteger(maxBatches) || maxBatches < 1 || maxBatches > 1000 || !Number.isInteger(maxRetries)
        || maxRetries < 0 || maxRetries > 10 || !Number.isInteger(limit) || limit < 1 || limit > 20
        || !Number.isFinite(pollSeconds) || pollSeconds < 0 || pollSeconds > 60)
      throw new FeedError("feed_policy_invalid");
    this.active = true; this.signal = signal; this.token = this.tokenProvider(); this.delivered = 0;
    try {
      if (typeof this.token !== "string" || !this.token) throw new FeedError("feed_access_denied");
      this.check();
      const identity = await this.json(this.server + "/runtime/auth/me");
      if (!exactKeys(identity, ["user_id"])) throw new FeedError("feed_protocol_invalid");
      const user = recordId(identity.user_id);
      const room = await this.json(this.path);
      if (!exactKeys(room, ["session_id", "scenario_id", "scenario_version", "rules_version", "state_version"])
          || room.session_id !== this.room || !Number.isSafeInteger(room.state_version) || room.state_version < 0)
        throw new FeedError("feed_scope_mismatch");
      const scope = await fingerprint([this.server + "/runtime/", user, this.room]);
      return await this.journal.withLock(scope, async () => {
        let batches = 0, retries = 0;
        while (batches < maxBatches) {
          this.check();
          let more;
          try { more = await this.batch(scope, limit); batches++; }
          catch (error) {
            if (!(error instanceof FeedError) || !error.retryable) throw error;
            if (retries >= maxRetries) throw new FeedError("feed_retries_exhausted");
            await this.pause(Math.min(0.25 * 2 ** retries, 4)); retries++; continue;
          }
          if (!watch && !more) return { status: "caught_up", batches, retries, new_messages: this.delivered };
          if (!more) await this.pause(pollSeconds);
        }
        return { status: "batch_limit", batches, retries, new_messages: this.delivered };
      });
    } finally { this.active = false; this.token = null; this.signal = null; }
  }
}
