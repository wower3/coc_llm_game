import { renderContinuation } from "./continuation-control.mjs?rev=case-1";
import { canAct, turnLabel } from "./page-session.mjs?rev=case-1";
import { ConversationSession } from "./conversation-session.mjs?rev=case-1";
import { renderCurrentScene } from "./current-scene.mjs?rev=scene-1";
import { createConversationView, mountDossierToggle } from "./conversation-view.mjs?rev=chat-1";
import { createDossierView } from "./dossier-view.mjs?rev=d004-1";
import { createEffectsView } from "./effects-view.mjs?rev=case-1";
import { renderPublicRolls } from "./roll-view.mjs";
import { isCaseClosed, renderCaseCompletion } from './case-status.mjs?rev=case-1';

const $ = id => document.getElementById(id);
const errors = {
  case_closed: '本次调查已结案，不能再提交新行动。记录和资料仍可查看。',
  page_login_failed: "账号或密码不正确，或登录暂时不可用。",
  page_access_lost: "登录或房间访问已失效。本页记录已清空，请重新登录。",
  page_server_invalid: "请填写完整的游戏服务地址。",
  page_protocol_invalid: "收到的内容不符合游戏协议，已停止接收。请联系房主检查。",
  page_network_interrupted: "连接暂时中断，请重新读取以确认进度。",
  page_response_incomplete: "回应没有完整收到，请重新读取；请先不要重复描述同一行动。",
  page_request_failed: "暂时无法完成操作，请重新读取或稍后再试。",
  page_metadata_unavailable: "无法保留接收位置或恢复信息。请检查浏览器存储，或重新登录并选择“仅在当前页面保留”。",
  page_metadata_invalid: "本页恢复信息不完整，已停止操作。请联系房主检查。",
  page_message_conflict: "记录的编号与内容不一致，已停止接收。请联系房主检查。",
  page_history_capacity: "本页已达到记录容量，请联系房主处理后再继续。",
  page_connection_window_ended: "本次接收已暂歇。点击重新读取，继续接收记录。",
  page_action_unavailable: "现在还不能提交新行动，请先处理待确认事项或重新读取。",
  page_action_invalid: "请填写不超过 8000 字的行动描述。",
  page_retry_changed: "请保留上次行动的原文再重试，或先重新读取原请求的结果。",
  page_actor_busy: "行动尚未处理完，暂时不能切换调查员。",
  page_confirmation_unavailable: "这次确认目前不可用。请重新读取；过期的请求需要房主处理。",
  page_confirmation_locked: "上次选择尚未确认，重试时需要沿用同一选择。",
  access_conflict: "房间记录已经变化，或请求内容与原记录不一致。请重新读取后检查。",
  room_busy: "房间正在处理已有行动，请稍后重新读取。",
  confirmation_expired: "这次确认已过期，请联系房主处理。",
  state_not_initialized: "房间尚未完成开局准备，请房主先确认开局。",
  invalid_request: "本次内容无法提交，请检查行动或房间编号。",
  service_unavailable: "游戏服务暂时不可用，请稍后重新读取。",
  feed_consumer_busy: "此房间已在另一个页面接收消息。请先关闭那里的接收，再在这里连接。",
  feed_persistence_unavailable: "此浏览器不能保留接收位置。请重新登录并选择“仅在当前页面保留”。",
  feed_journal_unavailable: "接收位置无法保存，已停止接收。请检查浏览器存储。",
  feed_journal_corrupt: "接收位置记录不完整，已停止接收。请联系房主检查。",
  feed_retries_exhausted: "连接未能恢复，请重新读取；原行动不会自动重发。",
  feed_service_unavailable: "消息接收暂时不可用，请重新读取。",
  feed_network_interrupted: "消息连接已中断，请重新读取。",
};

const storage = {
  getItem: key => window.localStorage.getItem(key),
  setItem: (key, value) => window.localStorage.setItem(key, value),
  removeItem: key => window.localStorage.removeItem(key),
};
let context = null, lastLocalAction = null;
const renderConversation = createConversationView();
mountDossierToggle(document, storage);
let renderExtra = () => {};
import { mountCombat } from "./combat-view.mjs";
let syncCombat = () => {};
let inspectPlaytest;
const app = new ConversationSession({ storage, locks: navigator.locks, changed: state => {
  render(state); renderExtra(state); inspectPlaytest?.(state); syncCombat(state);
} });
syncCombat = mountCombat(app, renderConversation);
const playtestRoom = document.body.dataset.playtestRoom;
if (playtestRoom) {
  const room = playtestRoom;
  $("server-url").value = location.origin;
  $("server-url").readOnly = true;
  $("room-code").value = room;
  $("room-code").readOnly = true;
  Promise.all([import("./playtest-entry.mjs?rev=recovery-1"), import("./playtest-panel.mjs?rev=opening-1")]).then(([entry, panel]) => {
    const welcome = entry.mountPlaytestEntry(app, room);
    const inspect = panel.mountPlaytestPanel(app, room);
    inspectPlaytest = state => { welcome(state); inspect(state); };
    inspectPlaytest(app.state);
  });
}

function setText(id, value) { $(id).textContent = value ?? ""; }
function render(state) {
  renderCaseCompletion($('case-completion'), state);
  renderCurrentScene($("current-scene"), state);
  renderPublicRolls($("public-rolls"), state.phase === "room" ? state.turn : null);
  const inRoom = state.phase === "room", signedIn = !!state.identity;
  $("gateway").hidden = inRoom; $("play").hidden = !inRoom;
  $("login-form").hidden = signedIn || !!playtestRoom; $("room-form").hidden = !signedIn;
  setText("gateway-heading", signedIn ? "继续你的调查" : "翻开你的档案");
  setText("gateway-caption", signedIn ? "输入房主提供的房间编号，回到故事中。" : "登录后，继续尚未结束的调查。");
  setText("lobby-user", state.identity?.user_id);
  $("login-button").disabled = state.loading; $("enter-button").disabled = state.loading;
  setText("login-button", state.loading && !signedIn ? "正在登录……" : "进入档案 ↗");
  setText("enter-button", state.loading && signedIn ? "正在读取房间……" : "继续调查 ↗");
  for (const id of ["login-name", "login-password", "server-url", "reception-mode", "room-code"]) $(id).disabled = state.loading;
  const explanation = playtestRoom && state.error === "page_login_failed" ? "默认测试账号暂时无法登录，请重试。"
    : state.error ? errors[state.error] || errors.page_request_failed : "";
  $("gateway-error").hidden = !explanation; setText("gateway-error", explanation);
  if (!signedIn || !inRoom && !state.loading) { context = null; lastLocalAction = null; $("action-text").value = ""; }
  renderConversation(state);
  if (!inRoom) {
    for (const id of ["confirmation-prompt", "confirmation-note", "last-action", "room-user", "room-id", "top-room", "case-scenario", "case-version", "state-version"])
      setText(id, "");
    $("member-list").replaceChildren(); delete $("member-list").dataset.value;
    $("character-select").replaceChildren(); $("confirmation").hidden = true;
    return;
  }
  const nextContext = JSON.stringify([app.api.server, state.identity.user_id, state.room.session_id, state.character]);
  if (context !== nextContext) { context = nextContext; lastLocalAction = null; $("action-text").value = ""; }
  if (state.lastAction && state.lastAction !== lastLocalAction && $("action-text").value.trim() === state.lastAction)
    $("action-text").value = "";
  lastLocalAction = state.lastAction;
  setText("top-room", state.room.session_id); setText("room-id", state.room.session_id);
  setText("case-scenario", state.room.scenario_id); setText("case-version", state.room.scenario_version);
  setText("room-user", state.identity.user_id); setText("state-version", String(state.room.state_version));
  const labels = { idle: "尚未连接", connecting: "正在读取", live: "正在接收", stopped: "接收已暂停" };
  setText("connection-status", labels[state.connection]); $("connection-status").dataset.state = state.connection;
  setText("case-status", isCaseClosed(state) ? state.caseStatus.status === 'closing' ? '调查收尾中' : '本次调查已结案'
    : state.loading ? "正在读取记录" : state.connection === "live" ? "记录接收中" : "等待重新连接");
  $("room-banner").hidden = !explanation && state.connection !== "stopped";
  setText("room-error", explanation || "接收已暂停，请重新读取。"); $("reconnect-button").disabled = state.loading || state.posting;
  $("refresh-button").disabled = state.loading || state.posting;
  const select = $("character-select"), options = state.controls.map(value => value.character_id);
  if (JSON.stringify([...select.options].map(option => option.value)) !== JSON.stringify(options)) {
    select.replaceChildren();
    if (!options.length) { const option = document.createElement("option"); option.textContent = "尚未分配"; option.value = ""; select.append(option); }
    else for (const id of options) { const option = document.createElement("option"); option.value = id; option.textContent = id; select.append(option); }
  }
  select.value = state.character || "";
  select.disabled = !options.length || state.loading || state.posting || state.occupied || state.uncertain || !!state.reply;
  setText("character-status", state.character ? "由你操作 · 行动按此身份处理" : "请房主为你分配调查员。");
  setText("member-count", String(state.members.length));
  const membership = JSON.stringify(state.members);
  if ($("member-list").dataset.value !== membership) {
    $("member-list").replaceChildren();
    for (const member of state.members) {
      const item = document.createElement("li"), role = document.createElement("span");
      item.append(document.createTextNode(member.user_id)); role.textContent = member.role === "owner" ? "房主" : "调查成员";
      item.append(role); $("member-list").append(item);
    }
    $("member-list").dataset.value = membership;
  }
  $("history-more").hidden = !state.historyMore && !state.actionHistoryMore; $("history-more").disabled = state.loading;
  const pending = state.turn?.pending; $("confirmation").hidden = !pending;
  if (pending) {
    setText("confirmation-prompt", pending.prompt);
    const expired = !pending.required && pending.expires_at <= Date.now() / 1000;
    $("cancel-check").hidden = pending.required === true;
    setText("confirm-check", "掷骰 ↗");
    setText("confirmation-note", expired ? "请求已过期，请联系房主处理。" : state.reply ? "上次选择尚待核对。重试会沿用同一选择。"
      : pending.required ? "这项判定已触发，掷骰后继续；离开页面会保存当前等待状态。" : "你可以掷骰，或暂不进行本次尝试。");
    for (const [id, decision] of [["confirm-check", "confirm"], ["cancel-check", "cancel"]])
      $(id).disabled = expired || state.posting || state.connection !== "live" || !!state.reply && state.reply.decision !== decision;
  } else { setText("confirmation-prompt", ""); setText("confirmation-note", ""); }
  setText("turn-status", state.loading ? "正在恢复调查记录……" : turnLabel(state));
  renderContinuation($("continue-turn"), state);
  $("last-action").hidden = true; setText("last-action", "");
  const closed = isCaseClosed(state);
  const retry = !closed && state.uncertain && state.connection === "live" && !state.loading && !state.posting;
  $("send-button").disabled = !canAct(state) && !retry;
  setText("send-button", state.posting ? "正在提交……" : state.uncertain ? "重试原行动 ↗" : "发送行动 ↑");
  $("action-text").disabled = closed || state.posting || !state.initialized || !state.character;
  $('action-form').querySelector('.input-wrap').hidden = closed;
  $('action-hint').hidden = closed;
  $('turn-status').hidden = closed && !state.turn?.processing.needs_attention;
  updateCount();
}

function updateCount() { setText("action-count", [...$("action-text").value].length + " / 8000"); }
$("login-form").addEventListener("submit", event => {
  event.preventDefault();
  const options = { server: $("server-url").value.trim(), login: $("login-name").value, password: $("login-password").value, memory: $("reception-mode").value === "memory" };
  $("login-password").value = ""; void app.attempt(() => app.login(options));
});
$("room-form").addEventListener("submit", event => {
  event.preventDefault();
  if (!playtestRoom) void app.attempt(() => app.enter($("room-code").value.trim()));
});
$("action-form").addEventListener("submit", async event => {
  event.preventDefault(); const submitted = await app.attempt(() => app.send($("action-text").value));
  if (submitted && !app.state.uncertain) { $("action-text").value = ""; updateCount(); }
});
$("action-text").addEventListener("input", updateCount);
$("action-text").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.ctrlKey && !event.altKey && !event.metaKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault(); if (!$("send-button").disabled) $("action-form").requestSubmit();
  }
});
for (const id of ["lobby-logout", "rail-logout", "room-logout"]) $(id).addEventListener("click", () => void app.attempt(() => app.logout()));
$("leave-button").addEventListener("click", () => app.leave());
$("character-select").addEventListener("change", () => void app.attempt(() => app.changeCharacter($("character-select").value)));
$("reconnect-button").addEventListener("click", () => void app.attempt(() => app.enter(app.state.room.session_id)));
$("refresh-button").addEventListener("click", () => void app.attempt(() => app.enter(app.state.room.session_id)));
$("history-more").addEventListener("click", () => void app.attempt(() => app.loadHistory()));
$("confirm-check").addEventListener("click", () => void app.attempt(() => app.respond("confirm")));
$("cancel-check").addEventListener("click", () => void app.attempt(() => app.respond("cancel")));
$("continue-turn")?.addEventListener("click", () => void app.attempt(() => app.continueTurn()));
window.addEventListener("pagehide", () => app.clear());
const dossierView = createDossierView(app), effectsView = createEffectsView(app, storage);
renderExtra = state => { dossierView(state); effectsView(state); };
render(app.state);
renderExtra(app.state);
