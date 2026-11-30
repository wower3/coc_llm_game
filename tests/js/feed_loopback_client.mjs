/** Native Node fetch verifies browser-compatible transport; no real browser UI. */
import { webcrypto } from "node:crypto";
import { createHash } from "node:crypto";
import { FeedClient, StorageJournal } from "../../src_test/front/runtime/client.mjs";
if (!globalThis.crypto) Object.defineProperty(globalThis, "crypto", { value: webcrypto });
let input = "";
for await (const chunk of process.stdin) input += chunk;
const config = JSON.parse(input), values = new Map(config.metadata || []);
const storage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
// Explicit Web Storage/Web Locks port doubles. Network and UTF-8 streams are native.
const locks = { request: async (name, options, run) => run({ name }) };
let token = null;
try {
  const login = await fetch(config.server + "/runtime/auth/login", { method: "POST", redirect: "error",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ login: config.login, password: config.password }) });
  if (!login.ok) throw new Error("login_failed");
  token = (await login.json()).access_token;
  const hashes = [];
  const client = new FeedClient({ server: config.server, sessionId: "room-a", tokenProvider: () => token,
    journal: new StorageJournal(storage, locks), consume: message => hashes.push(createHash("sha256").update(message.payload.text).digest("hex")) });
  const result = await client.run();
  if (hashes.some(hash => hash !== config.expected_text_sha256)) throw new Error("unexpected_prose");
  process.stdout.write(JSON.stringify({ result, consumed: hashes.length, text_hashes: hashes, metadata: [...values] }));
} catch (error) {
  process.stderr.write(JSON.stringify({ error: error.code || "client_script_failed" }));
  process.exitCode = 1;
} finally {
  if (token) {
    try { await fetch(config.server + "/runtime/auth/logout", { method: "POST", redirect: "error", headers: { Authorization: "Bearer " + token } }); }
    catch { /* Test cleanup never prints credentials or replaces the original result. */ }
  }
  token = null;
}
