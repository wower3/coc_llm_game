---
name: investigator-value
description: 回答当前调查员的一项明确数值问题，或核对剧本规定的具体门槛。
---

# 调查员数值的最小披露

普通检定交给 `check` 自动取数。判断角色能否行动时，先理解已确认的语义状态。若一项数值会改变判断，用 `run_skill_action` 调用 `read_investigator_value`。`arguments` 填 `kind`（`skill` 或 `attribute`）和 `key`，可选 `minimum` 以只核对门槛。用结果处理当前问题。
