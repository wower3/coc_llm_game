---
name: scene-state
description: 将已发生的时间、NPC 位置、状态条件和场景事实反映到运行记录时使用。
---

# 场景与角色状态

1. 先确定实际变化及其来源。调查员的普通移动用 `propose_turn.events.move_to`。NPC 地点变更用 `prepare_npc_move`。已经确认的新地点需要登记时，用 `prepare_world_location`。
2. 用 `prepare_time_advance` 表达实际过去的分钟数。用 `prepare_condition_change` 表达一项条件的加入或移除，按房间提供的工具参数选择角色或 NPC。受规则结算控制的后果由对应规则程序处理。
3. 明确需要记住的单项状态值用 `prepare_state_value`。写对应的键、事实值及来源。范围不清时先回查现场记录。
4. 把待审引用和发生事实按顺序送审。时间前值、NPC 现有状态和其他条件由程序读取。
