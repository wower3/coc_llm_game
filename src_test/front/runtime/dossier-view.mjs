/** Read-only dossier UI. All supplied strings use text nodes, including provenance. */
const labels = Object.freeze({ observation: "亲见与观察", npc_statement: "人物说法", player_hypothesis: "尚待核实的推测",
  rule_result: "规则结果", world_change: "已记录的变化", mixed: "综合记录", context_reply: "对话说明" });
const attributeLabels = Object.freeze({ strength: "力量", constitution: "体质", size: "体型", dexterity: "敏捷",
  intelligence: "智力", power: "意志", education: "教育", appearance: "外貌" });
const skillLabels = Object.freeze({ listen: "聆听", spot_hidden: "侦查", library_use: "图书馆使用" });
const vitals = [["hit_points", "生命"], ["sanity", "理智"], ["magic_points", "魔法"], ["luck", "幸运"]];
const errors = Object.freeze({ dossier_snapshot_changed: "资料已经变化，请重新读取当前记录。",
  dossier_protocol_invalid: "资料内容不完整，已停止展示这份资料。",
  dossier_identity_conflict: "同一份资料的内容不一致，请联系房主检查。",
  dossier_capacity: "本页记录已达到容量，请联系房主处理。",
  state_not_initialized: "角色资料尚未准备好，请联系房主。" });

function node(tag, name = "", text = null) {
  const value = document.createElement(tag); if (name) value.className = name;
  if (text !== null) value.textContent = String(text); return value;
}
const sources = item => item.source_categories ?? [{ source_event_id: item.source_event_id, category: item.category }];
const kinds = item => item.category === "mixed" ? [...new Set(sources(item).map(source => source.category))] : [item.category];

export function createDossierView(app) {
  const $ = id => document.getElementById(id);
  let workspace = "story", scope = null, lastData = null, lastFilter = null;
  const update = () => render(app.state);
  for (const button of document.querySelectorAll("[data-workspace]")) button.addEventListener("click", () => {
    if (!["story", "sheet", "notes"].includes(button.dataset.workspace)) return;
    workspace = button.dataset.workspace; update(); $("story-heading").focus({ preventScroll: true });
  });
  $("knowledge-filter").addEventListener("change", update);
  for (const id of ["refresh-dossier", "retry-dossier"]) $(id).addEventListener("click", () => void app.attempt(() => app.refreshDossier({ force: true })));
  $("inventory-more").addEventListener("click", () => void app.attempt(() => app.refreshDossier({ section: "inventory" })));
  $("knowledge-more").addEventListener("click", () => void app.attempt(() => app.refreshDossier({ section: "knowledge" })));

  function clear() {
    for (const id of ["sheet-name", "sheet-version", "inventory-count", "knowledge-count", "knowledge-mini-count", "dossier-side-status", "dossier-feedback-text"]) $(id).textContent = "";
    for (const id of ["sheet-vitals", "dossier-mini-vitals", "attribute-list", "skill-list", "inventory-list", "inventory-mini", "knowledge-list"]) $(id).replaceChildren();
    $("identity-heading").textContent = "你的调查员"; $("identity-heading").classList.remove("dossier-data-name");
    for (const option of $("character-select").options) option.textContent = option.value || "尚未分配";
    lastData = null; lastFilter = null;
  }
  function figures(sheet) {
    $("sheet-vitals").replaceChildren(); $("dossier-mini-vitals").replaceChildren();
    for (const [key, title] of vitals) {
      const tile = node("div", "vital-tile"); tile.append(node("span", "", title), node("strong", "", sheet.vitals[key]), node("small", "", "当前值"));
      $("sheet-vitals").append(tile);
      const mini = node("div", "mini-vital"); mini.append(node("span", "", title), node("strong", "", sheet.vitals[key])); $("dossier-mini-vitals").append(mini);
    }
    for (const [id, data, dictionary] of [["attribute-list", sheet.attributes, attributeLabels], ["skill-list", sheet.skills, skillLabels]]) {
      $(id).replaceChildren();
      for (const [key, value] of Object.entries(data)) {
        const item = node("div"); item.append(node("dt", "", Object.hasOwn(dictionary, key) ? dictionary[key] : key), node("dd", "", value)); $(id).append(item);
      }
      if (Object.keys(data).length === 0) $(id).append(node("p", "record-count", "暂无已提供的资料。"));
    }
  }
  function inventory(page) {
    $("inventory-list").replaceChildren(); $("inventory-mini").replaceChildren();
    for (const item of page.items) {
      const row = node("li", "inventory-item"), count = node("div", "item-quantity", item.quantity);
      count.append(node("small", "", "数量")); row.append(node("strong", "", item.name), count); $("inventory-list").append(row);
    }
    for (const item of page.items.slice(0, 3)) {
      const row = node("li"); row.append(node("span", "", item.name), node("small", "", "× " + item.quantity)); $("inventory-mini").append(row);
    }
    if (!page.items.length) $("inventory-mini").append(node("li", "mini-empty", "当前没有随身物品记录。"));
    else if (page.items.length > 3 || page.next_cursor) $("inventory-mini").append(node("li", "mini-empty", "完整记录见角色资料。"));
    $("inventory-count").textContent = "已读取 " + page.items.length + " 项";
    $("inventory-empty").hidden = page.items.length !== 0;
    $("inventory-empty").textContent = "当前调查员没有随身物品记录。";
    $("inventory-more").hidden = page.next_cursor === null;
  }
  function knowledge(page, category) {
    const visible = page.items.filter(item => category === "all" || item.category === category || kinds(item).includes(category));
    $("knowledge-list").replaceChildren();
    for (const item of visible) {
      const card = node("article", "knowledge-card"), badges = node("div", "knowledge-badges");
      for (const kind of [...new Set([item.category, ...kinds(item)])]) {
        const badge = node("span", "knowledge-badge", labels[kind]); badge.dataset.kind = kind; badges.append(badge);
      }
      card.append(badges, node("p", "", item.text));
      if (item.category === "context_reply") card.append(node("div", "knowledge-context-note", "对话说明；不代表新增的世界事实。"));
      else {
        const refs = sources(item), detail = node("details", "knowledge-source");
        detail.append(node("summary", "", "来源 · " + refs.length + " 条记录"));
        const list = node("ul");
        for (const ref of refs) { const line = node("li"); line.append(node("span", "", labels[ref.category]), node("code", "", ref.source_event_id)); list.append(line); }
        detail.append(list); card.append(detail);
      }
      $("knowledge-list").append(card);
    }
    $("knowledge-empty").hidden = visible.length !== 0;
    $("knowledge-empty").textContent = page.items.length === 0 ? "当前调查员还没有获准的调查记录。"
      : page.next_cursor ? "已读取的记录中没有此类型，可以继续读取。" : "当前没有这一类型的获准记录。";
    $("knowledge-count").textContent = "当前显示 " + visible.length + " 条 · 已读取 " + page.items.length + " 条";
    $("knowledge-mini-count").textContent = String(page.items.length) + (page.next_cursor ? "+" : "");
    $("knowledge-more").hidden = page.next_cursor === null;
  }
  function render(state) {
    if (state.phase !== "room") {
      clear();
      if (!state.identity || !state.loading) { scope = null; workspace = "story"; $("knowledge-filter").value = "all"; }
      return;
    }
    const nextScope = JSON.stringify([app.api.server, state.identity.user_id, state.room.session_id, state.character]);
    if (scope !== nextScope) { scope = nextScope; workspace = "story"; $("knowledge-filter").value = "all"; clear(); }
    for (const name of ["story", "sheet", "notes"]) $(name === "story" ? "story-workspace" : name + "-workspace").hidden = workspace !== name;
    for (const button of document.querySelectorAll("[data-workspace]")) {
      const selected = button.dataset.workspace === workspace; button.classList.toggle("selected", selected);
      if (selected) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
    }
    $("story-heading").textContent = { story: "调查记录", sheet: "你的调查员", notes: "调查笔记" }[workspace];
    $("story-heading").classList.toggle("sr-only", workspace === "story");
    document.querySelector(".scene-heading>p").hidden = workspace === "story";
    document.querySelector(".scene-heading>p").textContent = workspace === "story" ? ""
      : (document.body.dataset.preview === "true" ? "本地前端预览 · " : "") + (workspace === "sheet" ? "当前角色资料与随身物品" : "区分观察、人物说法与尚待核实的推测");
    const panel = state.dossier, matching = panel?.room === state.room.session_id && panel?.character === state.character && panel?.version === state.room.state_version;
    const data = matching ? panel.data : null, busy = !matching || panel.status === "loading" || panel.status === "more";
    let message = !state.character ? "请房主为你分配调查员。" : !state.initialized ? "角色资料尚未准备好。"
      : !matching || panel.status === "loading" ? "正在读取当前角色资料……"
      : panel.status === "error" ? errors[panel.error] || "资料暂时无法读取，请重新读取。"
      : panel.status === "more" ? "正在读取更多记录……" : state.connection === "stopped" ? "接收已暂停，显示上次读取的资料。" : "资料已更新。";
    if (lastData !== data) {
      clear(); lastData = data;
      if (data) {
        figures(data.sheet); inventory(data.inventory);
        $("sheet-name").textContent = data.sheet.name; $("sheet-version").textContent = "记录 " + data.state_version;
        $("identity-heading").textContent = data.sheet.name; $("identity-heading").classList.add("dossier-data-name");
        const option = [...$("character-select").options].find(option => option.value === state.character);
        if (option) option.textContent = data.sheet.name;
      }
    }
    if (data && (lastFilter !== $("knowledge-filter").value || lastData !== data)) {
      knowledge(data.knowledge, $("knowledge-filter").value); lastFilter = $("knowledge-filter").value;
    }
    $("dossier-side-status").textContent = message;
    $("dossier-feedback").hidden = workspace === "story" || !!data && panel.status !== "error" && panel.status !== "more";
    $("dossier-feedback-text").textContent = message;
    for (const id of ["refresh-dossier", "retry-dossier"]) $(id).disabled = !state.character || !state.initialized || busy || state.connection !== "live";
    for (const id of ["inventory-more", "knowledge-more"]) $(id).disabled = busy || !data || state.connection !== "live";
    $("knowledge-filter").disabled = !data;
    if (!data) { $("inventory-empty").hidden = true; $("knowledge-empty").hidden = true; $("inventory-more").hidden = true; $("knowledge-more").hidden = true; }
  }
  return render;
}
