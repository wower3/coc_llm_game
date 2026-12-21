const labels = { dodge: "闪避", fight_back: "反击", pass: "暂不攻击",
  wait_round: "等待一轮", retry_opening: "重新确认察觉检定" };

export function choices(data) {
  if (data.ended) return [];
  if (data.paused) return [["继续处理", { action: "continue", work_ref: data.work_ref }]];
  const check = data.confirmation;
  if (check) {
    const result = [[check.roll_saved ? "继续结算" : "确认掷骰", { action: "confirm", confirmation_ref: check.ref }]];
    if (check.modifiable && !check.roll_saved) result.push(["取消本次检定", { action: "modify", confirmation_ref: check.ref }]);
    return result;
  }
  return data.allowed.flatMap(action => action === "attack"
    ? data.targets.map(t => ["攻击" + t.name, { action, target_ref: t.ref }])
    : labels[action] ? [[labels[action], { action }]] : []);
}

function node(tag, className, text = "") {
  const el = document.createElement(tag);
  el.className = className;
  el.textContent = text;
  return el;
}

function transcript(log, data) {
  const scroll = document.getElementById("story-scroll");
  const following = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 100;
  const articles = data.history.map(entry => {
    const keeper = entry.role === "keeper";
    const article = node("article", "story-entry chat-entry chat-entry--" + (keeper ? "keeper" : "player"));
    const label = keeper ? "✦  守秘人" : "◇  " + data.actors.find(a => a.id === "0").name;
    const bubble = node("div", "chat-bubble");
    bubble.append(node("p", "story-text", entry.text));
    article.append(node("div", "chat-meta", label + (entry.request_kind === "question" ? " · 答疑" : " · 战斗")), bubble);
    return article;
  });
  const details = node("details", "");
  details.open = !!log.querySelector("details")?.open;
  details.append(node("summary", "", "参战者与检定记录 · " + data.rolls.length + " 次掷骰"));
  for (const a of data.actors)
    details.append(node("p", "", [a.name, a.weapon, a.condition, a.can_participate ? a.status : "暂不参战"].join(" · ")));
  for (const r of data.rolls)
    details.append(node("p", "", [r.name, r.label, r.value, r.level].join(" · ")));
  log.hidden = false;
  log.replaceChildren(...articles, details);
  if (following) scroll.scrollTop = scroll.scrollHeight;
}

export function mountCombat(app, renderConversation = () => {}) {
  const el = id => document.getElementById(id);
  const form = el("combat-form");
  if (!form) return () => {};
  const log = el("combat-log"), input = el("combat-text"), status = el("combat-status");
  let scope, path, mark, view, timer, generation = 0, busy = false, dirty = false;
  function button(label, onClick) {
    const btn = node("button", "button secondary", label);
    btn.type = "button";
    btn.addEventListener("click", onClick);
    el("combat-choices").append(btn);
  }
  function show(message = "") {
    const active = !!view && view.status !== "none";
    form.hidden = !active;
    el("action-form").hidden = active;
    el("combat-choices").replaceChildren();
    el("combat-input").hidden = el("combat-card").hidden = true;
    if (!active) {
      log.hidden = true;
      log.replaceChildren();
      return;
    }
    status.textContent = message || "正在准备战斗……";
    if (busy || view.status === "busy") return;
    const data = view.combat;
    if (!data) {
      if (view.status === "paused") {
        status.textContent = message || "战斗准备已暂停。";
        button("继续准备战斗", () => request("prepare"));
      }
      return;
    }
    transcript(log, data);
    const player = data.actors.find(a => a.id === "0");
    const round = data.round ? "第 " + data.round + " 轮" : "战斗开场";
    const decision = data.ended ? "战斗已结束，等待战后交接。" : data.paused ? data.pause_reason : data.decision;
    status.textContent = [round, "HP " + player.hp + "/" + player.max_hp, decision, message].filter(Boolean).join(" · ");
    if (data.ended) return;
    const card = data.confirmation;
    if (card && !data.paused) {
      const dice = card.expression || [card.target == null ? "" : "目标值 " + card.target,
        card.bonus ? "奖励骰 " + card.bonus : "", card.penalty ? "惩罚骰 " + card.penalty : ""].filter(Boolean).join(" · ");
      el("combat-card").textContent = [card.label, dice, card.goal, ...(card.reasons || []),
        card.kind === "general_check" ? (card.uses_action ? "消耗本次主动行动" : "保留本次主动行动") : ""].filter(Boolean).join("\n");
      el("combat-card").hidden = false;
    }
    for (const [label, command] of choices(data)) button(label, () => send(command));
    const canAct = !card && !data.allowed.includes("retry_opening");
    el("combat-input").hidden = data.paused || !(canAct || data.can_question);
    el("combat-send").disabled = !canAct;
    el("combat-ask").disabled = !data.can_question;
  }

  async function request(route = "", body, notice = "") {
    if (!scope || busy) return;
    clearTimeout(timer);
    const token = generation;
    busy = true;
    if (route) show(route === "commands" ? "正在处理战斗行动……" : "");
    try {
      const result = await app.api.request(path + (route ? "/" + encodeURIComponent(view.id) + "/" + route : ""),
        route ? { method: "POST", timeoutMs: 360000, body } : {});
      if (generation !== token) return;
      if (body?.message && input.value.trim() === body.message) input.value = "";
      const returned = view?.id && result.records?.some(r => r.turn_id === view.turn_id);
      view = result;
      if (returned) {
        log.replaceChildren();
        log.hidden = true;
        status.textContent = "战斗已结束，正在接续剧情……";
      }
      if (app.state?.story) {
        app.state.story.combat = { character: app.state.character, rows: result.records || [] };
        renderConversation(app.state);
      }
      if (returned) {
        await app.attempt(() => app.snapshot());
        if (generation !== token) return;
      }
      busy = false;
      show(notice);
      if (view.status === "pending") return request("prepare");
      if (view.status === "busy" || dirty) {
        dirty = false;
        timer = setTimeout(() => request(), 1500);
      }
    } catch {
      if (generation !== token) return;
      busy = false;
      if (route) {
        // Never repeat a command after a lost response. Read the authoritative state first.
        timer = setTimeout(() => request("", undefined, "请核对最新进度。"), 1000);
      } else if (view && view.status !== "none") {
        status.textContent = "暂时无法读取战斗进度。";
        el("combat-choices").replaceChildren();
        button("重新读取", () => request());
      } else mark = null;
    }
  }

  function send(command) {
    if (view?.status !== "active" || busy) return;
    return request("commands", { command_id: crypto.randomUUID(), expected_version: view.version, ...command });
  }
  function submit(kind) {
    const message = input.value.trim();
    if (message && !el(kind === "question" ? "combat-ask" : "combat-send").disabled)
      send({ action: "message", request_kind: kind, message });
  }
  form.addEventListener("submit", e => { e.preventDefault(); submit("action"); });
  el("combat-ask").addEventListener("click", () => submit("question"));
  input.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit("action"); }
  });
  return state => {
    const ready = state.phase === "room" && state.initialized && state.character;
    const next = ready ? JSON.stringify([app.api.server, state.identity.user_id, state.room.session_id, state.character]) : null;
    if (scope !== next) {
      generation++;
      clearTimeout(timer);
      scope = next;
      mark = view = null;
      dirty = busy = false;
      input.value = "";
      show();
    }
    if (!scope) return;
    const key = JSON.stringify([state.room.state_version, state.story.items.size, state.turn?.processing?.publication, state.connection, state.loading]);
    if (key === mark || state.loading) return;
    mark = key;
    path = app.api.actorPath(state.room.session_id, state.character) + "/combat";
    if (busy) dirty = true;
    else void request();
  };
}
