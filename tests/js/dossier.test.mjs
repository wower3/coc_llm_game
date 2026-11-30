import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { DossierSession } from "../../src_test/front/runtime/dossier-session.mjs";
import { validateDossier } from "../../src_test/front/runtime/dossier-client.mjs";
import { canAct } from "../../src_test/front/runtime/page-session.mjs?rev=d003-2";
if (!globalThis.crypto) globalThis.crypto = webcrypto;
const json = (value, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const clone = value => structuredClone(value);
const opts = { room: "room-a", character: "actor-a", version: 2 };
const note = (id = "note-1") => ({ knowledge_id: id, category: "npc_statement", text: "NPC_CLAIM_NOT_FACT",
  source_event_id: "source-one" });
function dossier(room = "room-a", version = 2) {
  return { schema_version: "character-dossier-1", session_id: room, character_id: "actor-a", state_version: version,
    record_version: 1, sheet: { name: "A_PRIVATE_NAME", attributes: { strength: 55 }, skills: { listen: 0 },
      vitals: { hit_points: 0, sanity: 54, magic_points: 12, luck: 45 } },
    inventory: { items: [{ item_id: "held-1", name: "PRIVATE_ITEM", quantity: 0, record_version: 1 }], next_cursor: null },
    knowledge: { session_id: room, character_id: "actor-a", state_version: version, items: [note()], next_cursor: null } };
}
function fixture() {
  const data = new Map(), f = { version: 2, reads: 0, status: 200, delay: null, page: null };
  const storage = { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) };
  f.fetch = async (url, request) => {
    const u = new URL(url), path = u.pathname, room = path.split("/")[3];
    if (path.endsWith("/auth/login")) return json({ access_token: "test-token-".repeat(5), token_type: "bearer", user_id: "user-a", expires_at: 9999999999 });
    if (path.endsWith("/auth/me")) return json({ user_id: "user-a" });
    if (/\/sessions\/[^/]+$/.test(path)) return json({ session_id: room, scenario_id: "test", scenario_version: "test", rules_version: "test", state_version: f.version });
    if (path.endsWith("/characters")) return json([{ session_id: room, character_id: "actor-a", controller_user_id: "user-a" }]);
    if (path.endsWith("/members")) return json([{ session_id: room, user_id: "user-a", role: "player", active: true }]);
    if (path.endsWith("/opening")) return json({ session_id: room, initialized: true, current_state_version: f.version, initial_state_version: 1 });
    if (path.endsWith("/turn")) return json({ busy: false, turn: null });
    if (path.endsWith("/feed")) return json({ schema_version: "feed-page-1", items: [], cursor: null, has_more: false });
    if (path.endsWith("/dossier")) {
      f.reads++; if (f.delay) { const delay = f.delay; f.delay = null; return delay; }
      if (f.status !== 200) return json({ error: f.status === 403 ? "access_denied" : f.status === 409 ? "access_conflict" : "service_unavailable" }, f.status);
      return json(f.page ? f.page(u) : dossier(room, f.version));
    }
    throw Error("unexpected route");
  };
  f.app = new DossierSession({ storage, fetchImpl: f.fetch, watch: false }); f.data = data;
  f.open = async () => { await f.app.login({ server: "http://fixture.invalid", login: "test", password: "test-only", memory: true }); f.app.pageStorage = storage; await f.app.enter("room-a"); };
  return f;
}

test("zero current values and quantity are valid without maximums or baseline", () => {
  const value = validateDossier(dossier(), opts);
  assert.equal(value.sheet.vitals.hit_points, 0); assert.equal(value.inventory.items[0].quantity, 0);
  assert.equal(Object.hasOwn(value, "baseline"), false); assert.equal(Object.hasOwn(value.sheet.vitals, "max_sanity"), false);
});

test("current scene allows a title only and rejects private scene material", () => {
  const value = dossier(); value.current_scene = {location_id: 'location_library', name: '图书馆'};
  assert.equal(validateDossier(value, opts).current_scene.name, '图书馆');
  value.current_scene.keeper_notes = 'secret'; assert.throws(() => validateDossier(value, opts));
  delete value.current_scene.keeper_notes; value.current_scene.location_id = '';
  assert.throws(() => validateDossier(value, opts));
  value.current_scene = null; assert.equal(validateDossier(value, opts).current_scene, null);
});
test("reject hidden fields and cross-room, actor or snapshot identities", () => {
  for (const mutate of [v => v.keeper_notes = "GM", v => v.sheet.baseline = {}, v => v.session_id = "other", v => v.character_id = "other", v => v.knowledge.state_version = 3]) {
    const value = dossier(); mutate(value); assert.throws(() => validateDossier(value, opts), /dossier_protocol_invalid/);
  }
});
test("mixed provenance stays mixed and cannot claim one source as a verified fact", () => {
  const value = dossier(); value.knowledge.items = [{ knowledge_id: "mixed-1", category: "mixed", text: "two claims",
    source_event_ids: ["claim", "guess"], source_categories: [{ source_event_id: "claim", category: "npc_statement" }, { source_event_id: "guess", category: "player_hypothesis" }],
    context_basis: null, basis: "approved_disclosure", availability: "approved_not_delivery_log" }];
  assert.equal(validateDossier(value, opts).knowledge.items[0].category, "mixed");
  value.knowledge.items[0].category = "observation"; assert.throws(() => validateDossier(value, opts), /dossier_protocol_invalid/);
});
test("context reply has no invented occurrence source", () => {
  const value = dossier(); value.knowledge.items = [{ knowledge_id: "reply-1", category: "context_reply", text: "clarification",
    source_event_ids: [], source_categories: [], context_basis: "current_turn", basis: "approved_disclosure", availability: "approved_not_delivery_log" }];
  assert.equal(validateDossier(value, opts).knowledge.items[0].source_event_ids.length, 0);
});
test("initial session integrates dossier reads without persisting names, prose or values", async () => {
  const f = fixture(); await f.open();
  assert.equal(f.app.state.dossier.status, "ready"); assert.equal(canAct(f.app.state), true);
  const stored = JSON.stringify([...f.data]);
  for (const value of ["A_PRIVATE_NAME", "PRIVATE_ITEM", "NPC_CLAIM_NOT_FACT", "sanity", "test-token"]) assert.ok(!stored.includes(value));
  f.app.clear(); assert.equal(f.app.state.dossier, undefined);
});
test("same-version data is reused in memory; version changes replace it from server", async () => {
  const f = fixture(); await f.open(); await f.app.snapshot(); assert.equal(f.reads, 1);
  f.version = 3; await f.app.snapshot(); assert.equal(f.reads, 2); assert.equal(f.app.state.dossier.data.state_version, 3);
  f.app.clear();
});
test("dossier failures do not loop retries or stop the narrative session", async () => {
  const f = fixture(); f.status = 503; await f.open();
  assert.equal(f.app.state.dossier.status, "error"); assert.equal(f.app.state.connection, "live");
  await f.app.snapshot(); await f.app.snapshot(); assert.equal(f.reads, 1);
  f.status = 200; await f.app.refreshDossier({ force: true }); assert.equal(f.reads, 2); assert.equal(f.app.state.dossier.status, "ready"); f.app.clear();
});
test("pagination merges only its section under the same snapshot", async () => {
  const f = fixture();
  f.page = u => {
    const value = dossier();
    if (u.searchParams.get("inventory_after")) { value.inventory.items = [{ item_id: "held-7", record_version: 1, name: "tail", quantity: 2 }]; }
    else { value.inventory.items = Array.from({ length: 6 }, (_, i) => ({ item_id: "held-" + (i + 1), record_version: 1, name: "item", quantity: i })); value.inventory.next_cursor = "held-6"; }
    return value;
  };
  await f.open(); const notes = clone(f.app.state.dossier.data.knowledge);
  await f.app.refreshDossier({ section: "inventory" });
  assert.equal(f.app.state.dossier.data.inventory.items.length, 7); assert.deepEqual(f.app.state.dossier.data.knowledge, notes); f.app.clear();
});
test("same-snapshot pagination cannot swap the confirmed scene", async () => {
  const f = fixture();
  f.page = u => {
    const value = dossier();
    value.current_scene = {location_id:'cemetery', name:u.searchParams.get('inventory_after') ? '不同场景' : '公墓'};
    if (!u.searchParams.get('inventory_after')) {
      value.inventory.items = Array.from({length:6}, (_,i) => ({item_id:'held-'+(i+1),record_version:1,name:'item',quantity:1}));
      value.inventory.next_cursor = 'held-6';
    } else value.inventory.items = [{item_id:'held-7',record_version:1,name:'tail',quantity:1}];
    return value;
  };
  await f.open();
  await f.app.refreshDossier({section:'inventory'});
  assert.equal(f.app.state.dossier.error,'dossier_identity_conflict');
  f.app.clear();
});
test("version conflict on pagination drops stale values and next snapshot recovers", async () => {
  const f = fixture(); await f.open(); f.app.state.dossier.data.inventory.next_cursor = "held-1"; f.status = 409;
  await f.app.refreshDossier({ section: "inventory" }); assert.equal(f.app.state.dossier.data, null);
  assert.equal(f.app.state.dossier.error, "dossier_snapshot_changed");
  f.status = 200; f.version = 3; await f.app.snapshot(); assert.equal(f.app.state.dossier.data.state_version, 3); f.app.clear();
});
test("403 clears the whole identity, including previously displayed dossier", async () => {
  const f = fixture(); await f.open(); f.status = 403;
  await f.app.attempt(() => f.app.refreshDossier({ force: true }));
  assert.equal(f.app.state.phase, "signed_out"); assert.equal(f.app.state.dossier, undefined); assert.equal(f.app.api.token, null);
});
test("slow response for an old room never paints over the new room", async () => {
  const f = fixture(); await f.open(); let release;
  f.delay = new Promise(resolve => { release = resolve; });
  const old = f.app.refreshDossier({ force: true });
  await f.app.enter("room-b"); release(json(dossier("room-a"))); await old;
  assert.equal(f.app.state.room.session_id, "room-b"); assert.equal(f.app.state.dossier.data.session_id, "room-b"); f.app.clear();
});
