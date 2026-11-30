const STATUS = { accepted: "已接收", ready: "等待导演", running: "处理中", waiting_input: "待确认", completed: "已结算",
  cancelled: "已取消", pending: "待处理", queued: "排队中" };

export function mountPlaytestPanel(game, roomId) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "button secondary test-open";
  button.textContent = "查看回合记录";
  document.getElementById("turn-status").after(button);

  const dialog = document.createElement("dialog");
  dialog.className = "test-dialog";
  dialog.setAttribute("aria-labelledby", "test-title");
  dialog.innerHTML = `
    <header><div><h2 id="test-title">实测回合记录</h2><p data-model></p></div>
      <button class="button secondary" data-close type="button" aria-label="关闭回合记录">关闭</button></header>
    <p data-status role="status"></p>
    <div class="test-bar">
      <label>玩家回合 <select data-turns></select></label>
      <button class="button secondary" data-refresh>刷新</button>
      <button class="button secondary" data-previous>较新</button>
      <button class="button secondary" data-more>更早</button>
    </div>
    <section data-detail hidden>
      <p data-summary></p>
      <div class="test-actions">
        <button class="button secondary" data-json>下载 JSON</button>
        <button class="button secondary" data-html>查看流程图</button>
        <button class="button secondary" data-save-html>下载 HTML</button>
        <button class="button secondary" data-stop hidden>结束未结算回合</button>
      </div>
      <iframe data-frame title="本回合交互流程图" sandbox="allow-scripts allow-downloads" hidden></iframe>
      <details data-raw><summary>展开 JSON</summary><pre></pre></details>
      <form data-feedback>
        <h3>本回合评价</h3>
        <div class="test-bar">
          <label>结论 <select name="rating" required>
            <option value="">请选择</option><option value="pass">通过</option><option value="issue">有问题</option>
            <option value="blocked">无法继续</option></select></label>
          <label>类型 <select name="category">
            <option value="experience">主持体验</option><option value="progress">剧情推进</option>
            <option value="spoiler">剧透</option><option value="check">检定</option>
            <option value="state">状态或恢复</option><option value="latency">延迟</option><option value="other">其他</option>
          </select></label>
        </div>
        <label class="test-note">具体观察 <textarea name="note" maxlength="4000" rows="3" placeholder="哪里有问题？你原本预期什么？"></textarea></label>
        <button class="button gold" type="submit">保存评价</button><p data-feedback-status role="status"></p>
      </form>
    </section>`;
  document.body.append(dialog);

  const get = name => dialog.querySelector(`[data-${name}]`);
  const form = get("feedback"), turns = get("turns"), frame = get("frame"), raw = get("raw");
  let selected, pendingFlow, offset = 0, generation = 0, enabled = false;

  function closeFrame() {
    frame.hidden = true;
    frame.removeAttribute("src");
    delete frame.dataset.ready;
    pendingFlow = null;
  }

  function clearDetails() {
    selected = null;
    get("detail").hidden = true;
    get("feedback-status").textContent = "";
    raw.open = false;
    raw.querySelector("pre").textContent = "";
    form.reset();
    closeFrame();
  }

  function current(ticket) { return enabled && dialog.open && ticket === generation; }

  async function request(path, options = {}) {
    if (!game.api?.token || game.api.server !== location.origin) throw new Error("not signed in");
    const response = await fetch("/playtest/turns" + path, { ...options, cache: "no-store", credentials: "omit",
      headers: { Authorization: "Bearer " + game.api.token, ...options.headers } });
    if (!response.ok) throw new Error("playtest request failed");
    return response;
  }

  async function select(id) {
    const ticket = ++generation;
    clearDetails();
    if (!id) return;
    get("status").textContent = "正在读取回合……";
    try {
      const record = await (await request("/" + encodeURIComponent(id) + ".json")).json();
      if (!current(ticket)) return;
      selected = record;
      const { status, processing } = record.view;
      const delivery = processing.publication === "succeeded" ? " · 正文已签收" : "";
      const points = record.checkpoints;
      const version = points.after?.state_version ?? record.turn.result_state_version;
      const state = version == null ? "" : ` · 状态版本 ${points.before?.state_version ?? "?"} → ${version}`;
      const attention = processing.needs_attention ? " · 处理已暂停" : "";
      const required = record.view.pending?.required || record.confirmations?.some(value => value.private_payload?.required === true);
      const expired = !required && record.view.pending?.expires_at <= Date.now() / 1000;
      get("stop").hidden = !!required || ["completed", "cancelled"].includes(status) || !(processing.director === "failed" || expired);
      get("summary").textContent = `${STATUS[status] ?? status}${delivery}${attention}${state} · 模型调用 ${record.model_calls.length} 次`;
      if (record.feedback) {
        for (const name of ["rating", "category", "note"]) form.elements[name].value = record.feedback[name];
        get("feedback-status").textContent = "已载入保存的评价";
      }
      get("status").textContent = "";
      get("detail").hidden = false;
    } catch {
      if (current(ticket)) get("status").textContent = "回合记录暂时不可用，可点击刷新。";
    }
  }

  async function list(nextOffset, preferred) {
    const ticket = ++generation;
    clearDetails();
    get("status").textContent = "正在读取回合列表……";
    try {
      const value = await (await request("?offset=" + nextOffset)).json();
      if (!current(ticket)) return;
      offset = nextOffset;
      const config = value.instance;
      get("model").textContent = `${config.model} · ${config.thinking_mode === "disabled" ? "关闭思考" : "默认思考"} · Harness v${config.director_semantic_version}`;
      const options = value.turns.map(turn => {
        const option = document.createElement("option");
        option.value = turn.turn_id;
        option.textContent = `${STATUS[turn.status] ?? turn.status} · ${Array.from(turn.message).slice(0, 50).join("")}`;
        return option;
      });
      turns.replaceChildren(...options);
      turns.disabled = !options.length;
      get("previous").disabled = offset === 0;
      get("more").disabled = !value.more;
      if (options.some(option => option.value === preferred)) turns.value = preferred;
      if (turns.value) void select(turns.value);
      else get("status").textContent = "这个房间还没有玩家回合。发送一个行动后再来查看。";
    } catch {
      if (current(ticket)) get("status").textContent = "回合列表暂时不可用，可点击刷新。";
    }
  }

  function download(blob, name) {
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.download = name; anchor.href = url; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function replay(save) {
    const record = selected;
    if (!record) return;
    const id = record.view.turn_id, ticket = generation;
    try {
      const path = "/" + encodeURIComponent(id);
      const response = await request(path + (save ? ".html" : "/flow"));
      const content = await (save ? response.blob() : response.json());
      if (!current(ticket)) return;
      if (save) download(content, id + ".html");
      else {
        closeFrame();
        pendingFlow = content;
        frame.src = "/playtest/viewer";
        frame.hidden = false;
      }
    } catch {
      if (current(ticket)) get("status").textContent = "流程图暂时不可用，可继续下载 JSON。";
    }
  }

  button.addEventListener("click", () => { dialog.showModal(); void list(0); });
  window.addEventListener("message", event => {
    if (event.source !== frame.contentWindow || event.origin !== "null" || frame.hidden) return;
    if (event.data?.type === "coc-flow-ready" && pendingFlow) {
      frame.contentWindow.postMessage(pendingFlow, "*");
      pendingFlow = null;
    }
    if (event.data?.type === "coc-flow-rendered") frame.dataset.ready = "true";
  });
  dialog.addEventListener("close", () => { generation++; clearDetails(); });
  get("close").onclick = () => dialog.close();
  turns.onchange = () => void select(turns.value);
  get("previous").onclick = () => void list(Math.max(0, offset - 20));
  get("more").onclick = () => void list(offset + 20);
  get("refresh").onclick = () => void list(offset, turns.value);
  get("json").onclick = () => {
    if (selected) download(new Blob([JSON.stringify(selected, null, 2)], { type: "application/json" }),
      selected.view.turn_id + ".json");
  };
  get("html").onclick = () => void replay(false);
  get("save-html").onclick = () => void replay(true);
  get("stop").onclick = async () => {
    if (!selected || !window.confirm("结束这个未结算的回合？已记录的确认和骰点仍可在回合记录中查看。")) return;
    const ticket = generation, id = selected.view.turn_id, control = get("stop");
    control.disabled = true;
    try {
      await request("/" + encodeURIComponent(id) + "/stop", {method:"POST",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify({revision: selected.view.revision})});
      if (!current(ticket)) return;
      await game.attempt(() => game.enter(roomId));
      if (current(ticket)) await list(0, id);
    } catch {
      if (current(ticket)) get("status").textContent = "回合未能结束，刷新后确认最新状态。";
    } finally { control.disabled = false; }
  };
  raw.addEventListener("toggle", () => {
    if (raw.open && selected) raw.querySelector("pre").textContent = JSON.stringify(selected, null, 2);
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!selected) return;
    const ticket = generation, submit = form.querySelector('button[type="submit"]');
    const feedback = Object.fromEntries(new FormData(form));
    submit.disabled = true;
    try {
      const response = await request("/" + encodeURIComponent(selected.view.turn_id) + "/feedback", {
        method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(feedback),
      });
      const saved = await response.json();
      if (!current(ticket)) return;
      selected.feedback = saved;
      if (raw.open) raw.querySelector("pre").textContent = JSON.stringify(selected, null, 2);
      get("feedback-status").textContent = "已保存";
    } catch {
      if (current(ticket)) get("feedback-status").textContent = "保存失败，当前填写内容可重试。";
    } finally { submit.disabled = false; }
  });

  return state => {
    enabled = state.phase === "room" && state.room.session_id === roomId;
    button.hidden = !enabled;
    if (!enabled && dialog.open) dialog.close();
  };
}
