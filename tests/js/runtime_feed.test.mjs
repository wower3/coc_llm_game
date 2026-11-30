import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { FeedClient, FeedError, MemoryJournal, StorageJournal } from "../../src_test/front/runtime/client.mjs";
import { SSEDecoder, fingerprint } from "../../src_test/front/runtime/sse.mjs";
if (!globalThis.crypto) Object.defineProperty(globalThis, "crypto", { value: webcrypto });

const message = (id = "message-1", text = "获准的中文叙述 🌙。", confirmed = false) => ({ message_id: id, event: "narration",
  payload: { schema_version: "narration-message-1", turn_id: "turn-1", state_version: 3, text },
  receipt_token: confirmed ? null : "r".repeat(43), reception: confirmed ? "acknowledged" : "awaiting_ack" });
function wire(items = [], { cursor = null, more = false, end = true } = {}) {
  let text = items.map(item => `id: ${item.message_id}\nevent: narration\ndata: ${JSON.stringify(item)}\n\n`).join("");
  if (end) text += "event: feed.end\ndata: " + JSON.stringify({ cursor: items.at(-1)?.message_id || cursor, has_more: more }) + "\n\n";
  return new TextEncoder().encode(text);
}
function response(bytes, size = 1) {
  return new Response(new ReadableStream({ start(controller) {
    for (let start = 0; start < bytes.length; start += size) controller.enqueue(bytes.slice(start, start + size));
    controller.close();
  }}), { headers: { "Content-Type": "text/event-stream" } });
}
function backend() {
  const state = { requests: [], events: 0, acks: 0, acknowledged: false, lostAck: false, custom: null };
  state.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    state.requests.push({ path, options });
    assert.equal(options.redirect, "error"); assert.equal(options.credentials, "omit");
    if (path.endsWith("/auth/me")) return Response.json({ user_id: "user-1" });
    if (path === "/runtime/sessions/room-a") return Response.json({ session_id: "room-a", scenario_id: "test", scenario_version: "v1", rules_version: "test", state_version: 3 });
    if (path.endsWith("/ack")) {
      state.acks++; state.acknowledged = true;
      if (state.lostAck && state.acks === 1) return Response.json({ error: "PRIVATE_ACK_RESPONSE" }, { status: 503 });
      return Response.json({ message_id: decodeURIComponent(path.split("/").at(-2)), reception: "acknowledged" });
    }
    if (path.endsWith("/events")) {
      state.events++;
      if (state.custom) return state.custom(options, state.events);
      const cursor = options.headers["Last-Event-ID"];
      return response(cursor ? wire([], { cursor }) : wire([message("message-1", undefined, state.acknowledged)]));
    }
    throw new Error("unexpected route");
  };
  return state;
}
function setup(options = {}) {
  const server = backend(), journal = options.journal || new MemoryJournal(), consumed = [], sleeps = [];
  const client = new FeedClient({ server: "http://testserver", sessionId: "room-a", tokenProvider: () => "PRIVATE_AUTH_TOKEN",
    consume: item => consumed.push(item), journal, fetchImpl: server.fetch, sleep: seconds => sleeps.push(seconds), ...options });
  return { client, server, journal, consumed, sleeps };
}
const scope = () => fingerprint(["http://testserver/runtime/", "user-1", "room-a"]);

test("bytewise Chinese, BOM, CRLF and multi-line data frame completely", () => {
  const bytes = new TextEncoder().encode("\uFEFF: heartbeat\r\nid: first\r\nevent: narration\r\ndata: 中文\r\ndata: 🌙\r\n\r\n");
  for (const size of [1, 2, 3, 7, bytes.length]) {
    const decoder = new SSEDecoder(), frames = [];
    for (let start = 0; start < bytes.length; start += size) frames.push(...decoder.push(bytes.slice(start, start + size)));
    frames.push(...decoder.push(new Uint8Array(), true));
    assert.deepEqual(frames, [{ event: "narration", data: "中文\n🌙", id: "first", explicitId: true }]);
  }
});
test("EOF drops an unfinished frame and never replaces invalid UTF-8 with prose", () => {
  let decoder = new SSEDecoder();
  assert.deepEqual(decoder.push(new TextEncoder().encode("data: partial")), []);
  assert.deepEqual(decoder.push(new Uint8Array(), true), []);
  decoder = new SSEDecoder(); decoder.push(new Uint8Array([0xe4, 0xb8]));
  assert.throws(() => decoder.push(new Uint8Array(), true), error => error.retryable === true);
});
test("ID inheritance does not fabricate an explicit message ID", () => {
  const frames = new SSEDecoder().push(new TextEncoder().encode("id: old\ndata: one\n\nid: bad\0id\ndata: two\n\ndata: three\n\n"));
  assert.deepEqual(frames.map(value => [value.id, value.explicitId]), [["old", true], ["old", false], ["old", false]]);
});
test("frame and stream budgets fail safely", () => {
  assert.throws(() => new SSEDecoder({ maxFrameChars: 4 }).push(new TextEncoder().encode("data: long")), /feed_frame_limit/);
  assert.throws(() => new SSEDecoder({ maxStreamBytes: 4 }).push(new TextEncoder().encode("longer")), /feed_stream_limit/);
});
test("consume clean payload, acknowledge then persist cursor; normal replay is deduplicated", async () => {
  const value = setup();
  assert.deepEqual(await value.client.run(), { status: "caught_up", batches: 1, retries: 0, new_messages: 1 });
  assert.equal(await value.journal.cursor(await scope()), "message-1");
  assert.equal(value.consumed[0].receipt_token, undefined);
  await value.client.run(); assert.equal(value.consumed.length, 1); assert.equal(value.server.acks, 1);
});
test("lost acknowledgement response retries from old cursor without rendering twice", async () => {
  const value = setup(); value.server.lostAck = true;
  const result = await value.client.run();
  assert.equal(result.new_messages, 1); assert.equal(result.retries, 1);
  assert.equal(value.server.events, 2); assert.equal(value.consumed.length, 1); assert.equal(value.server.acks, 1);
});
test("empty successful ACK response is treated as incomplete and replayed safely", async () => {
  const value = setup(), fetch = value.server.fetch;
  value.client.fetch = async (url, options) => {
    const result = await fetch(url, options);
    return url.endsWith("/ack") && value.server.acks === 1 ? new Response("") : result;
  };
  const result = await value.client.run();
  assert.equal(result.retries, 1); assert.equal(value.consumed.length, 1); assert.equal(value.server.acks, 1);
});
test("stream ending before feed.end reconnects with the actually confirmed ID", async () => {
  const value = setup();
  value.server.custom = (options, count) => response(count === 1 ? wire([message()], { end: false }) : wire([], { cursor: options.headers["Last-Event-ID"] }));
  const result = await value.client.run();
  assert.equal(result.retries, 1); assert.equal(value.consumed.length, 1);
  assert.equal(value.server.requests.at(-1).options.headers["Last-Event-ID"], "message-1");
});
test("consumer failure never acknowledges or advances", async () => {
  const value = setup({ consume: () => false });
  await assert.rejects(value.client.run(), /feed_consumer_failed/);
  assert.equal(value.server.acks, 0); assert.equal(await value.journal.cursor(await scope()), null);
});
test("identity conflicts reject changed text under an existing message ID", async () => {
  const value = setup(); await value.client.run();
  value.server.custom = () => response(wire([message("message-1", "changed", true)]));
  await assert.rejects(value.client.run(), /feed_message_identity_conflict/);
  assert.equal(value.consumed.length, 1);
});
test("unknown events and extra private message fields are rejected before ack", async () => {
  for (const bytes of [new TextEncoder().encode("event: unknown\ndata: {}\n\n"), wire([{ ...message(), private_debug: "PRIVATE" }])]) {
    const value = setup(); value.server.custom = () => response(bytes);
    await assert.rejects(value.client.run(), FeedError);
    assert.equal(value.server.acks, 0); assert.equal(value.consumed.length, 0);
  }
});
test("feed.end cannot jump to an unseen ID", async () => {
  const value = setup();
  value.server.custom = () => response(new TextEncoder().encode(new TextDecoder().decode(wire([message()])).replace('"cursor":"message-1"', '"cursor":"future"')));
  await assert.rejects(value.client.run(), /feed_protocol_invalid/);
  assert.equal(await value.journal.cursor(await scope()), "message-1");
});
test("bounded retries and authorization failures are distinct", async () => {
  const value = setup(); value.server.custom = () => new Response("PRIVATE_SERVER_BODY", { status: 503 });
  await assert.rejects(value.client.run({ maxRetries: 2 }), /feed_retries_exhausted/);
  assert.equal(value.server.events, 3); assert.deepEqual(value.sleeps, [0.25, 0.5]);
  for (const status of [401, 403, 307]) {
    const current = setup(); current.server.custom = () => new Response("PRIVATE_BODY", { status });
    await assert.rejects(current.client.run(), error => error instanceof FeedError && !error.retryable && !error.message.includes("PRIVATE"));
    assert.equal(current.server.events, 1); assert.deepEqual(current.sleeps, []);
  }
});
test("pagination uses stable confirmed IDs and a finite watch is bounded", async () => {
  const value = setup();
  value.server.custom = options => {
    const key = options.headers["Last-Event-ID"] === "message-1" ? "message-2" : "message-1";
    return response(wire([message(key)], { more: key === "message-1" }));
  };
  assert.equal((await value.client.run()).new_messages, 2);
  assert.equal(await value.journal.cursor(await scope()), "message-2");
  assert.equal(await value.journal.cursor(await fingerprint(["another-host", "user-1", "room-a"])), null);
  const empty = setup(); empty.server.custom = () => response(wire());
  assert.equal((await empty.client.run({ watch: true, maxBatches: 3, pollSeconds: 0 })).batches, 3);
});
test("cancel during waiting and identity switch before display stop the listener", async () => {
  const controller = new AbortController();
  const value = setup({ sleep: () => controller.abort() }); value.server.custom = () => response(wire());
  await assert.rejects(value.client.run({ watch: true, signal: controller.signal }), /feed_cancelled/);
  let token = "first"; const journal = new MemoryJournal(), stage = journal.stage.bind(journal);
  journal.stage = async (...args) => { const state = await stage(...args); token = "second"; return state; };
  const switched = setup({ tokenProvider: () => token, journal });
  await assert.rejects(switched.client.run(), /feed_identity_changed/);
  assert.equal(switched.consumed.length, 0); assert.equal(switched.server.acks, 0);
});
test("one active consumer and safe server origins", async () => {
  for (const server of ["http://user:secret@host", "ftp://host", "http://host/runtime", "http://host/?secret=true"])
    assert.throws(() => new FeedClient({ server, sessionId: "room-a" }), /feed_server_invalid/);
  const journal = new MemoryJournal();
  await journal.withLock("scope", async () => assert.rejects(journal.withLock("scope", () => {}), /feed_consumer_busy/));
});

class Storage {
  constructor() { this.values = new Map(); this.fail = false; }
  getItem(key) { return this.values.get(key) ?? null; }
  setItem(key, value) { if (this.fail) throw new Error("PRIVATE_QUOTA"); this.values.set(key, value); }
}
class Locks {
  constructor() { this.held = new Set(); }
  async request(key, options, run) {
    assert.equal(options.ifAvailable, true); assert.equal(options.signal, undefined);
    if (this.held.has(key)) return run(null);
    this.held.add(key); try { return await run({ name: key }); } finally { this.held.delete(key); }
  }
}
test("Web Storage adapter reconstructs metadata and scopes without plaintext credentials or prose", async () => {
  const storage = new Storage(), locks = new Locks(), journal = new StorageJournal(storage, locks);
  const value = setup({ journal }); await value.client.run();
  const reloaded = new StorageJournal(storage, locks);
  assert.equal(await reloaded.cursor(await scope()), "message-1");
  assert.equal(await reloaded.cursor(await fingerprint(["same-server", "other-user", "room-a"])), null);
  const raw = [...storage.values.values()].join("");
  for (const privateValue of ["PRIVATE_AUTH_TOKEN", "r".repeat(43), "获准的中文"]) assert.equal(raw.includes(privateValue), false);
});
test("quota failure prevents display and ack; corrupt metadata is never silently reset", async () => {
  const storage = new Storage(), locks = new Locks(); storage.fail = true;
  const value = setup({ journal: new StorageJournal(storage, locks) });
  await assert.rejects(value.client.run(), /feed_journal_unavailable/);
  assert.equal(value.server.acks, 0); assert.equal(value.consumed.length, 0);
  storage.fail = false; storage.values.set("coc.feed.v1:" + await scope(), '{"schema":"unknown"}');
  await assert.rejects(value.client.run(), /feed_journal_corrupt/);
  assert.equal(value.server.acks, 0);
});
test("persistent single-consumer lock refuses a second owner and capacity is finite", async () => {
  const storage = new Storage(), locks = new Locks(), one = new StorageJournal(storage, locks), two = new StorageJournal(storage, locks);
  await one.withLock("scope", async () => assert.rejects(two.withLock("scope", () => {}), /feed_consumer_busy/));
  const limited = new MemoryJournal({ maxEntries: 1 });
  await limited.stage("s", "one", await fingerprint("first"));
  await assert.rejects(limited.confirm("s", "one"), /feed_not_handled/);
  await assert.rejects(limited.stage("s", "two", await fingerprint("second")), /feed_journal_capacity/);
});
