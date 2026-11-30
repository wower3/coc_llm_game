/** Extend the stable D-003 session without changing its old preview behavior. */
import { PageSession } from "./page-session.mjs?rev=d006-3";
import { PageError } from "./api.mjs?rev=d003-2";
import { canonical } from "./sse.mjs";
import { readDossier } from "./dossier-client.mjs?rev=scene-1";

function merge(items, incoming, id) {
  const values = new Map(items.map(item => [item[id], item]));
  for (const item of incoming) {
    if (values.has(item[id]) && canonical(values.get(item[id])) !== canonical(item)) throw new PageError("dossier_identity_conflict");
    values.set(item[id], item);
  }
  if (values.size > 2000) throw new PageError("dossier_capacity");
  return [...values.values()].sort((a, b) => a[id] < b[id] ? -1 : a[id] > b[id] ? 1 : 0);
}

export class DossierSession extends PageSession {
  stop() { this.dossierAbort?.abort(); this.dossierSerial = (this.dossierSerial || 0) + 1; super.stop(); }
  async snapshot(generation = this.generation) {
    const operation = this.operation;
    await super.snapshot(generation);
    this.check(generation);
    if (operation !== this.operation) return;
    await this.refreshDossier();
  }
  async refreshDossier({ force = false, section = null } = {}) {
    if (this.state.phase !== "room" || !this.state.character || !this.state.initialized) return;
    const previous = this.state.dossier, room = this.state.room.session_id, character = this.state.character, version = this.state.room.state_version;
    const matches = previous?.room === room && previous?.character === character && previous?.version === version;
    if (!force && !section && matches) return;
    if (section && (!matches || previous.status !== "ready" || !["inventory", "knowledge"].includes(section)
      || previous.data[section].next_cursor === null)) throw new PageError("dossier_snapshot_changed");
    this.dossierAbort?.abort(); const controller = new AbortController(); this.dossierAbort = controller;
    const signal = this.roomAbort.signal, abort = () => controller.abort(), generation = this.generation;
    signal.addEventListener("abort", abort, { once: true });
    const serial = this.dossierSerial = (this.dossierSerial || 0) + 1;
    const operation = this.operation;
    const current = () => {
      this.check(generation);
      if (serial !== this.dossierSerial || controller.signal.aborted || this.operation !== operation
        || this.state.character !== character || this.state.room?.session_id !== room || this.state.room.state_version !== version)
        throw new PageError("page_cancelled");
    };
    this.state.dossier = { room, character, version, status: section ? "more" : "loading", data: section ? previous.data : null, error: null };
    this.emit();
    try {
      const after = section ? previous.data[section].next_cursor : "";
      const data = await readDossier(this.api, { room, character, version,
        inventoryAfter: section === "inventory" ? after : "", knowledgeAfter: section === "knowledge" ? after : "" }, controller.signal);
      current();
      if (section) {
        if (data.record_version !== previous.data.record_version || canonical(data.sheet) !== canonical(previous.data.sheet)
          || canonical(data.current_scene ?? null) !== canonical(previous.data.current_scene ?? null))
          throw new PageError("dossier_identity_conflict");
        const items = merge(previous.data[section].items, data[section].items, section === "inventory" ? "item_id" : "knowledge_id");
        const combined = structuredClone(previous.data); combined[section] = { ...data[section], items };
        this.state.dossier = { room, character, version, status: "ready", data: combined, error: null };
      } else this.state.dossier = { room, character, version, status: "ready", data, error: null };
      this.emit();
    } catch (error) {
      if (this.generation !== generation || serial !== this.dossierSerial) return;
      if ([401, 403].includes(error.status)) throw error;
      if (error.code === "page_cancelled") {
        // An action overtook this read. A subsequent snapshot will retry its version.
        this.state.dossier = undefined; this.emit(); return;
      }
      this.state.dossier = { room, character, version, status: "error", data: null,
        error: error.code === "access_conflict" ? "dossier_snapshot_changed" : error.code || "dossier_unavailable" };
      this.emit();
    } finally { signal.removeEventListener("abort", abort); }
  }
}
