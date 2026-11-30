/** Display only a dossier from the same confirmed room, investigator and version. */
export function currentSceneLabel(state) {
  if (state.phase !== "room") return null;
  if (!state.character) return "尚未选择调查员";
  if (!state.initialized) return "场景尚未准备好";
  const panel = state.dossier;
  if (panel?.room !== state.room.session_id || panel?.character !== state.character
      || panel?.version !== state.room.state_version || !panel.data) {
    return panel?.status === "error" ? "场景暂时无法读取" : "正在读取场景……";
  }
  return panel.data.current_scene?.name ?? "尚未确认场景";
}

export function renderCurrentScene(target, state) {
  if (!target) return;
  const label = currentSceneLabel(state);
  target.hidden = label === null;
  target.querySelector("strong").textContent = label ?? "";
}
