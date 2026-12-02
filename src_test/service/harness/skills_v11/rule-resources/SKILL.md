---
name: rule-resources
description: 已发生的行动引出明确的魔法值消耗时使用。
---

# 规则资源

先核对发生的行动和适用规则。用 `run_skill_action` 填 `action` 和 `arguments`。魔法消耗调用 `spend_magic`，参数为 `goal` 和 `points`。只有回包"本房间可通过 run_action 执行"列表中列出的操作才可用；未列出的操作不要调用。

程序读取当前资源并核对规则。用真实返回的计算结果支持本轮提案。
