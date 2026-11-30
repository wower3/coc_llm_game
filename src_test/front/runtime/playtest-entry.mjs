import { fingerprint } from "./sse.mjs";

// An operator may reset the saved test room while retaining its identity.
// Only a verified, not-yet-started room can discard its old reception pointers.
export async function clearUnstartedPlaytestPointers(storage, server, user, room) {
  const scope = await fingerprint([server + "/runtime/", user, room]);
  storage?.removeItem("coc.page.v1:" + scope);
  storage?.removeItem("coc.feed.v1:" + scope);
}

export async function syncPlaytestRecovery(storage, server, user, room, generation) {
  if (generation == null) return;
  if (typeof generation !== "string" || !/^[a-f0-9]{32}$/.test(generation)) throw new Error("invalid recovery generation");
  const scope = await fingerprint([server + "/runtime/", user, room]);
  const key = "coc.playtest.recovery.v1:" + scope;
  if (storage?.getItem(key) === generation) return;
  await clearUnstartedPlaytestPointers(storage, server, user, room);
  storage?.setItem(key, generation);
}

export function openingPlaceholder(state) {
  if (state.loading) return ["正在读取调查记录……", "已保存的开场与调查记录会在这里显示。"];
  if (state.turn?.command_id !== "playtest-opening-turn") return ["记录尚未写下。", "准备好后，描述你的行动。"];
  if (state.connection === "stopped") return ["开场记录接收暂停。", "点「重新读取」恢复接收。"];
  if (state.turn.processing.needs_attention) return ["开场处理已暂停。", "可在「查看回合记录」里确认进度。"];
  if (state.turn.status === "cancelled") return ["开场已结束。", "你可以描述接下来的行动。"];
  if (state.turn.pending) return ["开场正在等待确认。", "请处理下方的确认请求。"];
  if (state.turn.status === "completed") return ["正在接收开场白……", "收到后会自动显示在这里。"];
  return ["守密人正在准备开场……", "开场会在核对完成后自动显示。"];
}

export function mountPlaytestEntry(game, roomId) {
  const byId = id => document.getElementById(id);
  const heading = byId("gateway-heading"), caption = byId("gateway-caption"), button = byId("enter-button");
  const emptyStory = byId("story-empty"), emptyTitle = emptyStory.firstChild, emptyCopy = emptyStory.querySelector("span");
  emptyStory.setAttribute("role", "status");
  heading.insertAdjacentHTML("beforebegin", '<p class="test-flag">本机实测</p>');
  const defaultLogin = document.createElement("button");
  defaultLogin.id = "playtest-login";
  defaultLogin.className = "button primary wide";
  defaultLogin.type = "button";
  byId("login-form").after(defaultLogin);
  defaultLogin.onclick = () => void game.attempt(() => game.login({ server: location.origin, useDefaultAccount: true }));
  const notice = document.createElement("p");
  notice.className = "test-entry-notice";
  notice.setAttribute("role", "status");
  notice.hidden = true;
  button.before(notice);

  let token, entry, busy = false, error = "";
  const inLobby = () => game.state.phase === "lobby" && game.api?.token === token;

  async function request(path, method = "GET") {
    const response = await fetch("/playtest/" + path, { method, cache: "no-store", credentials: "omit",
      headers: { Authorization: "Bearer " + token } });
    if (!response.ok) throw new Error("playtest entry unavailable");
    return await response.json();
  }

  function draw(state) {
    if (!inLobby() || !token) return;
    heading.textContent = entry ? (entry.started ? `继续《${entry.title}》` : `欢迎来到《${entry.title}》`) : "调查档案";
    caption.textContent = entry?.started ? "载入已保存的进度，接着调查。"
      : "守密人会先介绍眼前的情形，接下来的行动由你决定。";
    button.disabled = busy || state.loading;
    button.textContent = busy || state.loading ? "正在准备……"
      : !entry ? "重新读取档案" : entry.started ? "继续调查 ↗" : "开始调查 ↗";
    notice.hidden = !error;
    notice.textContent = error;
  }

  async function load(currentToken) {
    busy = true;
    error = "";
    draw(game.state);
    try {
      const data = await request("entry");
      if (inLobby() && token === currentToken) {
        await syncPlaytestRecovery(game.storage, game.api.server, game.state.identity.user_id, roomId, data.recovery_generation);
        if (!data.started) await clearUnstartedPlaytestPointers(
          game.storage, game.api.server, game.state.identity.user_id, roomId);
        if (inLobby() && token === currentToken) entry = data;
      }
    } catch {
      if (inLobby() && token === currentToken) error = "暂时无法读取调查档案，请重试。";
    } finally {
      if (token === currentToken) { busy = false; draw(game.state); }
    }
  }

  byId("room-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (!inLobby() || busy || game.state.loading) return;
    const currentToken = token;
    if (!entry) { await load(currentToken); return; }
    busy = true;
    error = "";
    draw(game.state);
    try {
      if (!entry.started) {
        await request("start", "POST");
        if (!inLobby() || token !== currentToken) return;
        entry.started = true;
      }
      await game.attempt(() => game.enter(roomId));
    } catch {
      if (inLobby() && token === currentToken) {
        entry = null;
        error = "开场请求尚未确认，请重新读取档案。";
      }
    } finally {
      if (token === currentToken) { busy = false; draw(game.state); }
    }
  });

  return state => {
    defaultLogin.hidden = state.phase !== "signed_out";
    defaultLogin.disabled = state.loading;
    defaultLogin.textContent = state.loading ? "正在进入……" : "使用默认账号进入 ↗";
    if (state.phase === "signed_out") {
      heading.textContent = "打开调查档案";
      caption.textContent = "用本机测试账号进入《追书人》。";
    }
    if (state.phase === "room" && !emptyStory.hidden) {
      const [title, copy] = openingPlaceholder(state);
      if (emptyTitle.textContent !== title) emptyTitle.textContent = title;
      if (emptyCopy.textContent !== copy) emptyCopy.textContent = copy;
    }
    if (state.phase !== "lobby" || !game.api?.token) {
      token = null;
      entry = null;
      busy = false;
      error = "";
      return;
    }
    if (token !== game.api.token) {
      token = game.api.token;
      void load(token);
    }
    draw(state);
  };
}
