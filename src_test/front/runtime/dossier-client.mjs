/** Strict public dossier wire validation; no GM data, maximum-value guesses or storage. */
import { exactKeys, recordId } from "./sse.mjs";
import { PageError, segment } from "./api.mjs?rev=d003-2";

const require = condition => { if (!condition) throw new PageError("dossier_protocol_invalid"); };
const amount = value => Number.isSafeInteger(value) && value >= 0;
const text = value => typeof value === "string" && value.trim().length > 0 && value.length <= 20000;
const categories = ["observation", "npc_statement", "player_hypothesis", "rule_result", "world_change"];

function sheet(value) {
  require(exactKeys(value, ["name", "attributes", "skills", "vitals"]) && text(value.name));
  require(exactKeys(value.vitals, ["hit_points", "magic_points", "sanity", "luck"]));
  require(Object.values(value.vitals).every(amount));
  for (const map of [value.attributes, value.skills]) {
    require(map !== null && typeof map === "object" && !Array.isArray(map) && Object.keys(map).length <= 300);
    require(Object.entries(map).every(([key, value]) => /^[a-z][a-z0-9_.-]{0,95}$/.test(key) && amount(value)));
  }
}

export function validateKnowledge(value) {
  const legacy = exactKeys(value, ["knowledge_id", "category", "text", "source_event_id"]);
  require(legacy || exactKeys(value, ["knowledge_id", "category", "text", "source_event_ids", "source_categories", "context_basis", "basis", "availability"]));
  recordId(value.knowledge_id); require(text(value.text));
  if (legacy) { require(categories.includes(value.category)); recordId(value.source_event_id); return; }
  require([...categories, "mixed", "context_reply"].includes(value.category) && value.basis === "approved_disclosure"
    && value.availability === "approved_not_delivery_log" && Array.isArray(value.source_event_ids)
    && Array.isArray(value.source_categories) && value.source_event_ids.length <= 100
    && value.source_event_ids.length === value.source_categories.length);
  const ids = new Set();
  for (const [index, source] of value.source_categories.entries()) {
    require(exactKeys(source, ["source_event_id", "category"]) && categories.includes(source.category));
    recordId(source.source_event_id); require(value.source_event_ids[index] === source.source_event_id && !ids.has(source.source_event_id));
    ids.add(source.source_event_id);
  }
  require(value.category === "context_reply" ? value.context_basis === "current_turn" && ids.size === 0
    : value.context_basis === null && ids.size > 0);
  const kinds = new Set(value.source_categories.map(source => source.category));
  if (value.category !== "context_reply") require(value.category === "mixed" ? kinds.size > 1 : kinds.size === 1 && kinds.has(value.category));
}

function page(items, next, id, after, limit) {
  require(Array.isArray(items) && items.length <= limit);
  let previous = after;
  for (const item of items) { recordId(item[id]); require(item[id] > previous); previous = item[id]; }
  require(next === null || items.length > 0 && next === previous);
}

export function validateDossier(value, { room, character, version = null, inventoryAfter = "", knowledgeAfter = "", limit = 6 }) {
  const fields = ["schema_version", "session_id", "character_id", "state_version", "record_version", "sheet", "inventory", "knowledge"];
  require((exactKeys(value, fields) || exactKeys(value, [...fields, "current_scene"]))
    && value.schema_version === "character-dossier-1" && value.session_id === room && value.character_id === character
    && amount(value.state_version) && amount(value.record_version) && (version === null || value.state_version === version));
  sheet(value.sheet);
  if (value.current_scene != null) {
    require(exactKeys(value.current_scene, ["location_id", "name"]) && text(value.current_scene.name));
    recordId(value.current_scene.location_id);
  }
  require(exactKeys(value.inventory, ["items", "next_cursor"]));
  page(value.inventory.items, value.inventory.next_cursor, "item_id", inventoryAfter, limit);
  for (const item of value.inventory.items) require(exactKeys(item, ["item_id", "record_version", "name", "quantity"])
    && amount(item.record_version) && amount(item.quantity) && text(item.name));
  const known = value.knowledge;
  require(exactKeys(known, ["session_id", "character_id", "state_version", "items", "next_cursor"])
    && known.session_id === room && known.character_id === character && known.state_version === value.state_version);
  page(known.items, known.next_cursor, "knowledge_id", knowledgeAfter, limit);
  known.items.forEach(validateKnowledge);
  return structuredClone(value);
}

export async function readDossier(api, options, signal) {
  const { room, character, version = null, inventoryAfter = "", knowledgeAfter = "", limit = 6 } = options;
  const query = new URLSearchParams({ limit: String(limit), ...(version !== null ? { expected_state_version: String(version) } : {}),
    ...(inventoryAfter ? { inventory_after: inventoryAfter } : {}), ...(knowledgeAfter ? { knowledge_after: knowledgeAfter } : {}) });
  const result = await api.request(api.actorPath(room, character) + "/dossier?" + query, { signal });
  return validateDossier(result, options);
}
