---
name: scene-state
description: 当已发生的行动需要更新场景、NPC 或会影响规则的时间时使用。
---

# 场景与角色状态

普通等待由主持叙述承接。遇到剧本倒计时、状态到期或昼夜边界时，根据实际行动确定经过时间，让程序更新时钟并处理适用的规则。若等待会被中途事件打断，先主持到打断点。

用 `run_skill_action` 传入 `action` 和对应的 `arguments`。

| 程序操作 | 参数与用法 |
|---|---|
| `prepare_time_advance` | `minutes` 为正整数，`source_event` 填已读发生记录或本提案中在前的事件编号。 |
| `prepare_condition_change` | 填 `condition`、`present`、`evidence`。基础房间另填 `npc` 和状态描述。扩展房间用 `subject: {kind, id}`，按规则填条件 ID 和可选的 `until`（自开局累计分钟）。 |
| `prepare_npc_move` | 填 `npc`、`location`、`evidence`。`location: null` 表示已无可确认的位置。 |
| `prepare_world_location` | 填 `location`、`evidence`，登记有实际依据的新地点。 |
| `prepare_state_value` | 填 `key`、`value`、`evidence`，给 `npc` 时更新该 NPC 的单项状态。 |

状态变更至少引用一条发生记录。剧本摘录可以支持「入口在哪」，实际等待由发生记录支持。若需要加五分钟，在 `propose_turn.events` 第一项写等待事实，再放入以下操作返回的引用。

```json
{"action":"prepare_time_advance","arguments":{"minutes":5,"source_event":"e1"}}
```

`e1` 代表同一提案第一项事实。调查员移动可用事实对象的 `move_to`。
