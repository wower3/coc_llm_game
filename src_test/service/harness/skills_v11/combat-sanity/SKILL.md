---
name: combat-sanity
description: 处理实际交锋、战斗轮与剧本配置的理智触发。
---

# 战斗与理智主持

先判断实际威胁、参与者、发起方和玩家已经选择的应对。需要玩家决定应对时，询问会改变交锋结果的问题。用 `run_skill_action` 调用 `combat_check`，在 `arguments` 说明 `goal` 并选本次 `kind`。

- `combat_exchange` 填 `target`（交锋 ID）及适用的 `initiator`、`attack`、`response`。发起方为 `investigator` 或 `npc`，攻击为 `fist`、`claw` 或 `firearm`，应对为 `dodge`、`fight_back`、`cover` 或 `none`。选项须符合房间配置和实际选择。
- `cause_sanity` 填 `target`（已配置的理智原因 ID）。
- `advance_combat_round` 在当轮参与者已行动或放弃行动、会影响结果的应对已处理后使用。一次战斗轮可以跨多次玩家输入。轮数和按轮发生的规则后果由程序处理。

独立明骰由程序逐项请求玩家确认。遇到一项结果引出另一项检定或中途取消时，查看[复合检定与恢复](references/compound-checks.md)。用已保存的实际结果判断命中、伤害和状态，并写入提案。
