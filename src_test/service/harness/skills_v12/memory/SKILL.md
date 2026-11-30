---
name: memory
description: 回查会影响当前判断的旧线索、获知和未决事项，或整理带来源的笔记。
---

# 带来源的记忆

先明确哪条旧材料会影响当前判断。用 [筛选来源](scripts/filter_sources.py) 查看已经发生的事件或确认过的知识。

- 调用 `run_script`，将 `script` 填为 `filter_memory_sources`。在 `arguments` 中可填短词 `text`（原文包含该词）、`limit`（默认 6，最多 20）、上一页的 `after_ref`。省略 `text` 可浏览该页。即使此页没匹配，只要有 `next_cursor` 就可以续查。
- 返回 `items`，各条有正文和短引用 `ref`。同一事件、类别、受众和内容的重复项会折叠。遇到不同的说法或知情范围时分开记录。
- 通过 `run_skill_action` 调用 `memory_read`，填 `summary_id` 读单条，或用 `after_id` 和 `limit` 分页。用 `memory_save` 提交 `items`，每项含 `note`、`sources`，后者填脚本实际返回的短引用。

关键推进、规则结算或披露依赖旧材料时，沿笔记回查正式记录。遇到相互冲突的说法或多人获知范围时，查看[冲突说法与受众](references/conflicting-accounts.md)。
