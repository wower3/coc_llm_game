---
name: scene-state
description: 当已发生的行动改变调查员或 NPC 的生命值、属性、技能、物品数量、其他数值、场景状态或规则时间时使用。
---

# 场景与角色状态

普通等待由主持叙述承接。遇到剧本倒计时、状态到期或昼夜边界时，根据实际行动确定经过时间，让程序更新时钟并处理适用的规则。若等待会被中途事件打断，先主持到打断点。

用 `run_skill_action` 传入 `action` 和对应的 `arguments`。

| 程序操作 | 参数与用法 |
|---|---|
| `prepare_time_advance` | `minutes` 为正整数。 |
| `prepare_condition_change` | 填 `condition`、`present`。基础房间另填 `npc` 和状态描述。扩展房间用 `subject: {kind, id}`，按规则填条件 ID 和可选的 `until`（自开局累计分钟）。 |
| `prepare_npc_move` | 填 `npc`、`location`。`location: null` 表示已无可确认的位置。 |
| `prepare_world_location` | 填 `location`，登记有实际依据的新地点。 |
| `modify_value` | 变更已有数值。填 `target`、`field`、`operation`、`value`、`reason`。目标填“当前调查员”、“世界”、人物或物品名，重名用实体 ID。字段填中文名或已有键。 |
| `prepare_state_value` | 记录世界或 NPC 的普通状态变量，如开关、标记或文字。填 `key`、`value`，指定 NPC 时填 `npc`。 |

数值变化优先用 `add`，减少填负数，明确最终值时才用 `set`。需要检定时先取得真实结果。已由规则扣除的理智、魔法值或伤害不重复计算。例：

```json
{"action":"modify_value","arguments":{"target":"当前调查员","field":"生命值","operation":"add","value":-2,"reason":"落石伤害实掷为 2。"}}
```

只把返回的 `ref` 放进 `operations`。返回 `skipped` 表示没有对应记录，正常继续主持，保留有依据的叙事后果，不补数值、不重试。

程序自动关联本轮事实。若需要加五分钟，在 `propose_turn.settlement.facts` 写等待事实，再放入以下操作返回的引用。

```json
{"action":"prepare_time_advance","arguments":{"minutes":5}}
```

调查员本轮结束地点填入 `settlement.scene_after`。
