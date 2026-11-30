const levels = { critical: "大成功", extreme: "极难成功", hard: "困难成功", regular: "普通成功",
  failure: "失败", fumble: "大失败" };

export function renderPublicRolls(container, turn) {
  if (!container) return;
  const lines = (turn?.public_rolls ?? []).map(roll =>
    roll.label + " · " + roll.value
    + (roll.level ? " · " + levels[roll.level] : "")
    + (roll.passed === false && !["failure", "fumble"].includes(roll.level) ? " · 未达到本次难度" : "")
    + (roll.loss === null ? "" : " · 理智损失 " + roll.loss));
  const text = lines.join("\n");
  if (container.textContent !== text) container.textContent = text;
  container.hidden = !text;
}
