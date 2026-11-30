---
name: memory
description: 回查会影响当前判断的旧线索、获知和未决事项，或整理带来源的笔记。
---

# 带来源的记忆

明确要回查的问题。需要整理时区分观察、NPC 说法和玩家猜测，保留场景和受众。用 `run_skill_action` 选择 `action`，`arguments` 按需要填写。

- `memory_read` 填 `summary_id` 读单条，或用 `after_id` 和 `limit` 分页。
- `memory_sources` 使用可选的 `after_ref`、`limit` 找实际来源及其短引用。
- `memory_save` 填 `items`，每项包含 `note`、`sources`。使用当前执行段取得的来源短引用。

关键推进、规则结算或披露依赖旧材料时，沿笔记回查原始记录。遇到相互冲突的说法或多人获知范围时，查看[冲突说法与受众](references/conflicting-accounts.md)。
