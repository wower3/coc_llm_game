import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { PageSession, PageMetadata, StoryLog, canAct, canContinue, turnLabel } from "../../src_test/front/runtime/page-session.mjs";
import { renderContinuation } from "../../src_test/front/runtime/continuation-control.mjs";
import { RuntimeApi, turnView, visibleMessage } from "../../src_test/front/runtime/api.mjs";
import { renderPublicRolls } from "../../src_test/front/runtime/roll-view.mjs";
import { FeedClient } from "../../src_test/front/runtime/client.mjs";

if (!globalThis.crypto) globalThis.crypto = webcrypto;
const json = (value, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const message = text => ({ message_id: "message-one", event: "narration", payload: { schema_version: "narration-message-1", turn_id: "older-turn", state_version: 2, text } });
const makeTurn = (body, character = "actor-a") => ({ turn_id: "turn-one", command_id: body.command_id, character_id: character,
  status: "accepted", revision: 0, base_state_version: body.expected_state_version, result_state_version: null, pending: null,
  processing: { director: "queued", narration: "not_queued", publication: "not_queued", needs_attention: false } });
const tick = () => new Promise(resolve => setImmediate(resolve));

test("public results render from trusted turn data and private roll fields are rejected", () => {
  const roll = { roll_id: "roll-one", label: "理智检定", value: 72, passed: false, level: "failure", loss: 6 };
  const view = { ...makeTurn({ command_id: "action", expected_state_version: 1 }), public_rolls: [roll] };
  const panel = { textContent: "", hidden: true };
  renderPublicRolls(panel, turnView(view, "actor-a"));
  assert.equal(panel.textContent, "理智检定 · 72 · 失败 · 理智损失 6");
  assert.equal(panel.hidden, false);
  assert.throws(() => turnView({ ...view, public_rolls: [{ ...roll, hidden_rule: "private" }] }, "actor-a"));
  renderPublicRolls(panel, null);
  assert.equal(panel.textContent, "");
  assert.equal(panel.hidden, true);
});

function fixture(options = {}) {
  const data = new Map(), storage = { getItem: key => data.get(key) ?? null, setItem: (key, value) => { if (f.quota) throw Error("quota"); data.set(key, value); } };
  const f = { data, storage, requests: [], turn: null, user: "player-user", commandPosts: 0, replyPosts: 0, quota: false };
  f.fetch = async (url, request) => {
    const path = new URL(url).pathname, method = request.method ?? "GET", body = request.body ? JSON.parse(request.body) : null;
    f.requests.push({ path, method, body });
    if (path.endsWith("/auth/login")) { f.user = body.login === "other" ? "other-user" : "player-user"; return json({ access_token: "coc1_" + "secret".repeat(8), token_type: "bearer", user_id: f.user, expires_at: 9999999999 }); }
    if (path.endsWith("/auth/me")) return json({ user_id: f.user });
    if (path.endsWith("/auth/logout")) return new Response(null, { status: 204 });
    const room = path.split("/")[3], character = f.user === "player-user" ? "actor-a" : "actor-b";
    if (/\/sessions\/[^/]+$/.test(path)) return json({ session_id: room, scenario_id: "protocol_only", scenario_version: "test-only", rules_version: "test-only", state_version: 2 });
    if (path.endsWith("/characters")) return json([{ session_id: room, character_id: character, controller_user_id: f.user }]);
    if (path.endsWith("/members")) return json([{ session_id: room, user_id: f.user, role: f.owner ? "owner" : "player", active: true }]);
    if (path.endsWith("/opening")) return json({ session_id: room, initialized: true, current_state_version: 2, initial_state_version: 1 });
    if (path.endsWith("/turn")) return json({ busy: !!f.turn, turn: f.turn });
    if (path.endsWith("/feed")) return json({ schema_version: "feed-page-1", items: [{ ...message(f.user === "player-user" ? "FIRST_PRIVATE_TEXT" : "OTHER_PRIVATE_TEXT"), receipt_token: null, reception: "acknowledged" }], cursor: "message-one", has_more: false });
    if (/\/commands\/[^/]+$/.test(path)) return json(f.turn?.command_id === decodeURIComponent(path.split("/").at(-1)) ? f.turn : null);
    if (/\/turns\/[^/]+$/.test(path)) return json(f.turn);
    if (path.endsWith("/commands") && method === "POST") {
      if (f.closeOnSubmit) { f.commandPosts++; f.caseState = 'closing'; return json({error:'case_closed'},409); }
      f.commandPosts++; f.turn = makeTurn(body, character);
      if (f.lostSubmit) { f.lostSubmit = false; throw Error("controlled lost response"); }
      return json(f.turn, 202);
    }
    if (path.endsWith("/confirmations")) {
      f.replyPosts++; f.lastReply = body;
      f.turn = { ...f.turn, status: "ready", revision: f.turn.revision + 1, pending: null };
      if (f.lostReply) { f.lostReply = false; throw Error("controlled lost confirmation"); }
      return json(f.turn);
    }
    if (path.endsWith("/continue")) {
      f.continuePosts = (f.continuePosts ?? 0) + 1; f.lastContinue = body;
      if (f.holdContinue) await f.holdContinue;
      const { continuation, ...turn } = f.turn;
      f.turn = { ...turn, processing: { ...turn.processing, director: "queued", needs_attention: false } };
      if (f.lostContinue) { f.lostContinue = false; throw Error("controlled lost continuation"); }
      return json(f.turn, 202);
    }
    throw Error("unexpected route");
  };
  f.app = new PageSession({ storage, fetchImpl: f.fetch, watch: false, ...options });
  f.login = (app = f.app, login = "player") => app.login({ server: "http://fixture.invalid", login, password: "TEST_PASSWORD_ONLY", memory: true });
  // Durable page metadata is tested even when feed persistence uses a separate explicit mode.
  f.open = async (app = f.app) => { await f.login(app); app.pageStorage = storage; await app.enter("room-a"); };
  return f;
}

const pausedTurn = () => ({ ...makeTurn({ command_id: "original-action", expected_state_version: 2 }),
  status: "ready", revision: 4, continuation: { kind: "director", job_revision: 9 },
  processing: { director: "failed", narration: "not_queued", publication: "not_queued", needs_attention: true } });

function caseFixture() {
  const f = fixture();
  const read = f.app.readCurrent.bind(f.app);
  f.app.readCurrent = async (...args) => [...await read(...args), {status:f.caseState ?? 'open'}];
  return f;
}

test('closing and closed rooms stop new actions while preserving records across refresh', async () => {
  const f = caseFixture(); await f.open(); assert.equal(canAct(f.app.state),true);
  for (const status of ['closing','closed']) {
    f.caseState = status; await f.app.snapshot();
    assert.equal(canAct(f.app.state),false);
    await assert.rejects(f.app.send('我再调查一下'),/case_closed/);
    assert.equal(f.commandPosts,0);
    assert.equal(f.app.state.story.items.size,1);
    assert.match(turnLabel(f.app.state),/收尾|结案/);
  }
  await f.app.enter('room-a'); assert.equal(f.app.state.caseStatus.status,'closed');
  assert.equal(f.app.state.story.items.size,1);
  f.app.leave(); assert.equal(f.app.state.caseStatus,null);
  f.caseState='open'; await f.app.enter('room-b'); assert.equal(canAct(f.app.state),true);
});

test('closure racing a submit refreshes authority and keeps final message reception running', async () => {
  const f = caseFixture(); await f.open(); f.closeOnSubmit = true;
  const generation = f.app.generation;
  assert.equal(await f.app.attempt(()=>f.app.send('服务器已结案时提交的行动')),false);
  assert.equal(f.commandPosts,1); assert.equal(f.turn,null);
  assert.equal(f.app.state.caseStatus.status,'closing');
  assert.equal(f.app.state.connection,'live'); assert.equal(f.app.generation,generation);
  assert.equal(f.app.roomAbort.signal.aborted,false); assert.equal(f.app.state.uncertain,false);
  f.app.state.story.upsert({...message('结局正文继续送达'),message_id:'final-message'});
  assert.equal(f.app.state.story.items.get('final-message').payload.text,'结局正文继续送达');
  await assert.rejects(f.app.send('重试'),/case_closed/); assert.equal(f.commandPosts,1);
});

test('a closing command with a lost response is recovered without replaying it', async () => {
  const f = caseFixture(); await f.open(); f.lostSubmit = true;
  await assert.rejects(f.app.send('交代结论'),/page_network_interrupted/);
  assert.equal(f.app.state.uncertain,true); const original = f.turn.turn_id;
  f.caseState='closing'; f.turn={...f.turn,status:'completed',result_state_version:2,
    processing:{director:'succeeded',narration:'queued',publication:'not_queued',needs_attention:false}};
  await f.app.snapshot(); assert.equal(f.app.state.turn.turn_id,original);
  assert.equal(f.app.state.uncertain,false); assert.equal(f.commandPosts,1);
  assert.equal(canAct(f.app.state),false);
});

test('closed cases retain narration continuation but never offer a new director attempt', async () => {
  const f=caseFixture(); f.owner=true; f.turn=pausedTurn(); f.caseState='closing'; await f.open();
  assert.equal(canContinue(f.app.state),false);
  f.turn={...f.turn,status:'completed',result_state_version:2,continuation:{kind:'narration',job_revision:9},
    processing:{director:'succeeded',narration:'failed',publication:'not_queued',needs_attention:true}};
  await f.app.snapshot(); assert.equal(canContinue(f.app.state),true);
  const button={}; renderContinuation(button,f.app.state); assert.equal(button.hidden,false);
  assert.match(turnLabel(f.app.state),/继续处理/); assert.equal(canAct(f.app.state),false);
});

test("owner continuation uses the original turn, guards double clicks and never submits a command", async () => {
  const f = fixture(); f.owner = true; f.turn = pausedTurn(); await f.open();
  assert.equal(canContinue(f.app.state), true); assert.equal(canAct(f.app.state), false);
  const button = {}; renderContinuation(button, f.app.state); assert.equal(button.hidden, false); assert.equal(button.disabled, false);
  let release; f.holdContinue = new Promise(resolve => { release = resolve; });
  const pending = f.app.continueTurn();
  assert.equal(canContinue(f.app.state), false);
  await assert.rejects(f.app.continueTurn(), /page_action_unavailable/);
  release(); await pending;
  assert.deepEqual(f.lastContinue, { kind: "director", expected_revision: 4, expected_job_revision: 9 });
  assert.equal(f.continuePosts, 1); assert.equal(f.commandPosts, 0);
  assert.equal(f.app.state.turn.turn_id, "turn-one");
  renderContinuation(button, f.app.state); assert.equal(button.hidden, true); f.app.clear();
});

test("lost continuation response recovers by reading without issuing another grant", async () => {
  const f = fixture(); f.owner = true; f.turn = pausedTurn(); await f.open(); f.lostContinue = true;
  assert.equal(await f.app.attempt(() => f.app.continueTurn()), false);
  await f.app.enter("room-a");
  assert.equal(f.continuePosts, 1); assert.equal(f.commandPosts, 0);
  assert.equal(f.app.state.turn.processing.director, "queued"); f.app.clear();
});

test("nonowners and confirmations have no continuation action; malformed offers are refused", async () => {
  const f = fixture(); f.turn = pausedTurn(); await f.open();
  assert.equal(canContinue(f.app.state), false);
  await assert.rejects(f.app.continueTurn(), /page_action_unavailable/);
  assert.throws(() => turnView({ ...pausedTurn(), continuation: { kind: "director", job_revision: -1 } }, "actor-a"));
  assert.throws(() => turnView({ ...pausedTurn(), continuation: { kind: "narration", job_revision: 9 } }, "actor-a"));
  assert.equal(f.continuePosts, undefined); f.app.clear();
});

test("visible messages stay plain values; identity collisions and hidden fields stop", () => {
  const log = new StoryLog(), item = message('<img src=x onerror="alert(1)">');
  log.upsert(item); log.upsert(item); assert.equal(log.items.size, 1);
  assert.equal([...log.items.values()][0].payload.text, item.payload.text);
  assert.throws(() => log.upsert(message("changed")), /page_message_conflict/);
  assert.throws(() => visibleMessage({ ...item, private_payload: "GM_ONLY" }), /page_protocol_invalid/);
});

test("rehydration uses authorized history and stores only scoped IDs", async () => {
  const f = fixture(); await f.open();
  assert.equal(canAct(f.app.state), true); assert.equal(f.app.state.story.items.size, 1);
  await f.app.send("我观察门口。");
  assert.equal(f.commandPosts, 1); assert.equal(f.app.state.occupied, true);
  assert.equal(canAct(f.app.state), false);
  const persisted = JSON.stringify([...f.data]);
  for (const secret of ["TEST_PASSWORD_ONLY", "coc1_", "FIRST_PRIVATE_TEXT", "我观察门口", "Bearer"]) assert.ok(!persisted.includes(secret));
  assert.equal(f.app.state.lastAction, "我观察门口。"); f.app.clear();
});

test("lost submit response is recovered by GET, including a new page instance", async () => {
  const f = fixture(); await f.open(); f.lostSubmit = true;
  assert.equal(await f.app.attempt(() => f.app.send("原行动")), false);
  assert.equal(f.app.state.uncertain, true); assert.equal(f.commandPosts, 1);
  const next = new PageSession({ storage: f.storage, fetchImpl: f.fetch, watch: false });
  await f.open(next);
  assert.equal(next.state.turn.command_id, f.turn.command_id); assert.equal(next.state.uncertain, false);
  assert.equal(f.commandPosts, 1); assert.equal(next.state.story.items.size, 1);
  f.app.clear(); next.clear();
});

test("explicit retry resolves the original command before any POST", async () => {
  const f = fixture(); await f.open(); f.lostSubmit = true;
  await f.app.attempt(() => f.app.send("同一个行动"));
  // Simulate reconnection without changing the original metadata.
  f.app.roomAbort = new AbortController(); f.app.state.connection = "live";
  await f.app.send("同一个行动");
  assert.equal(f.commandPosts, 1); assert.equal(f.app.state.uncertain, false); f.app.clear();
});

test("a modified uncertain action is never sent under the original ID", async () => {
  const f = fixture(); await f.open(); f.lostSubmit = true;
  await f.app.attempt(() => f.app.send("原文")); f.app.state.connection = "live";
  await assert.rejects(f.app.send("改写后的行动"), /page_retry_changed/);
  assert.equal(f.commandPosts, 1); f.app.clear();
});

test("quota failure stops before submitting any command", async () => {
  const f = fixture(); await f.open(); f.quota = true;
  await assert.rejects(f.app.send("不会发送"), /page_metadata_unavailable/);
  assert.equal(f.commandPosts, 0); f.app.clear();
});

test("waiting confirmation survives reload and uses server identity/version", async () => {
  const f = fixture(); await f.open(); await f.app.send("听一听");
  f.turn = { ...f.turn, status: "waiting_input", pending: { request_id: "ask-one", prompt: "是否进行聆听？", expected_state_version: 2, expires_at: 9999999999 } };
  await f.app.enter("room-a"); assert.equal(f.app.state.turn.pending.prompt, "是否进行聆听？");
  await f.app.respond("confirm");
  assert.deepEqual(f.lastReply, { request_id: "ask-one", expected_state_version: 2, decision: "confirm" });
  assert.equal(f.app.state.turn.status, "ready"); f.app.clear();
});

test("lost confirmation response locks the decision and resolves by rereading", async () => {
  const f = fixture(); await f.open(); await f.app.send("准备行动");
  f.turn = { ...f.turn, status: "waiting_input", pending: { request_id: "ask-one", prompt: "是否继续？", expected_state_version: 2, expires_at: 9999999999 } };
  await f.app.snapshot(); f.lostReply = true;
  await f.app.attempt(() => f.app.respond("cancel")); assert.equal(f.app.saved.reply.decision, "cancel");
  f.app.state.connection = "live";
  await assert.rejects(f.app.respond("confirm"), /page_confirmation_locked/);
  await f.app.enter("room-a"); assert.equal(f.app.saved.reply, null); assert.equal(f.replyPosts, 1); f.app.clear();
});

test("expired requests and failed processing never enable a new action", async () => {
  const f = fixture(); await f.open(); await f.app.send("准备");
  f.turn = { ...f.turn, status: "waiting_input", pending: { request_id: "expired", prompt: "旧确认", expected_state_version: 2, expires_at: 1 } };
  await f.app.snapshot(); await assert.rejects(f.app.respond("confirm"), /page_confirmation_unavailable/);
  assert.match(turnLabel(f.app.state), /过期/); assert.equal(f.replyPosts, 0); assert.equal(canAct(f.app.state), false);
  f.turn = { ...f.turn, status: "processing", pending: null, processing: { ...f.turn.processing, director: "failed", needs_attention: true } };
  await f.app.snapshot(); assert.match(turnLabel(f.app.state), /暂停/); assert.equal(canAct(f.app.state), false); f.app.clear();
});

test("required confirmation rejects cancellation and survives its old deadline", async () => {
  const f = fixture(); await f.open(); await f.app.send("处理已经触发的后果");
  f.turn = { ...f.turn, status: "waiting_input", pending: { request_id: "required-one", prompt: "请进行理智检定",
    expected_state_version: 2, expires_at: 1, required: true } };
  await f.app.enter("room-a");
  assert.equal(f.app.state.turn.pending.required, true);
  assert.match(turnLabel(f.app.state), /必需判定/);
  assert.equal(canAct(f.app.state), false);
  await assert.rejects(f.app.respond("cancel"), /page_confirmation_unavailable/);
  assert.equal(f.replyPosts, 0);
  await f.app.respond("confirm");
  assert.equal(f.lastReply.decision, "confirm"); assert.equal(f.replyPosts, 1); f.app.clear();
});

test("required confirmation flag rejects non-boolean wire values", async () => {
  const f = fixture(); await f.open(); await f.app.send("观察");
  f.turn = { ...f.turn, status: "waiting_input", pending: { request_id: "bad-required", prompt: "请掷骰",
    expected_state_version: 2, expires_at: 9999999999, required: "true" } };
  await assert.rejects(f.app.snapshot(), /page_protocol_invalid/); f.app.clear();
});

test("changing rooms and users clears text and never inherits another actor's command", async () => {
  const f = fixture(); await f.open(); f.app.state.lastAction = "LOCAL_PRIVATE_ACTION";
  await f.app.enter("room-b"); assert.equal(f.app.state.lastAction, null);
  f.app.clear(); assert.equal(f.app.state.story.items.size, 0);
  await f.login(f.app, "other"); f.app.pageStorage = f.storage; await f.app.enter("room-a");
  assert.equal(f.app.state.character, "actor-b");
  assert.equal([...f.app.state.story.items.values()][0].payload.text, "OTHER_PRIVATE_TEXT");
  assert.equal(f.app.saved.command, null); f.app.clear();
});

test("authorization failure removes all in-memory room content", async () => {
  const f = fixture(); await f.open();
  f.app.fail({ code: "access_denied", status: 403 });
  assert.equal(f.app.state.phase, "signed_out"); assert.equal(f.app.state.room, null);
  assert.equal(f.app.state.story.items.size, 0); assert.equal(f.app.api.token, null);
});

test("stale snapshot cannot replace a newly accepted turn", async () => {
  const f = fixture(); await f.open();
  const current = f.app.api.current.bind(f.app.api); let release;
  const deferred = new Promise(resolve => { release = resolve; }); let first = true;
  f.app.api.current = (...args) => { if (first) { first = false; return deferred; } return current(...args); };
  const oldSnapshot = f.app.snapshot(); await tick();
  await f.app.send("新行动"); release({ busy: false, turn: null }); await oldSnapshot;
  assert.equal(f.app.state.turn.turn_id, "turn-one"); assert.equal(f.app.state.occupied, true); f.app.clear();
});

test("error text never echoes an unknown private server body and redirects are refused", async () => {
  let request;
  const api = new RuntimeApi("http://fixture.invalid", async (url, options) => { request = options; return json({ error: "GM_PRIVATE_BODY" }, 503); });
  api.token = "test-token";
  await assert.rejects(api.me(), error => error.code === "page_request_failed" && !error.message.includes("GM_PRIVATE"));
  assert.equal(request.redirect, "error"); assert.equal(request.credentials, "omit"); assert.equal(request.cache, "no-store");
});

test("invalid metadata cannot introduce hidden text fields", () => {
  const data = new Map([["coc.page.v1:scope", JSON.stringify({ character: "actor", turn: null, command: null, reply: null, text: "PRIVATE" })]]);
  const meta = new PageMetadata({ getItem: key => data.get(key), setItem() {} }, "scope");
  assert.throws(() => meta.load(), /page_metadata_unavailable/);
});

test("native fetch is invoked with the global receiver", async () => {
  const api = new RuntimeApi("http://fixture.invalid", function () {
    assert.equal(this, globalThis); return Promise.resolve(json({ user_id: "player-user" }));
  });
  api.token = "test-token";
  assert.equal((await api.me()).user_id, "player-user");
});

test("feed transport also preserves the native global fetch receiver", async () => {
  const client = new FeedClient({ server: "http://fixture.invalid", sessionId: "room-a", tokenProvider: () => "test-token", consume() {},
    fetchImpl: function (url) {
      assert.equal(this, globalThis);
      if (url.endsWith("/auth/me")) return Promise.resolve(json({ user_id: "player-user" }));
      if (url.endsWith("/room-a")) return Promise.resolve(json({ session_id: "room-a", scenario_id: "test", scenario_version: "test", rules_version: "test", state_version: 2 }));
      return Promise.resolve(new Response('event: feed.end\ndata: {"cursor":null,"has_more":false}\n\n', { headers: { "Content-Type": "text/event-stream" } }));
    } });
  assert.equal((await client.run()).status, "caught_up");
});
