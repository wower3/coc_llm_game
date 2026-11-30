---
name: critical-progress-check
description: 核对本轮新增事实是否满足关键事件或阶段条件，或是否需要纠正阶段。
---

# 关键阶段推进核对

从已确认阶段出发，用已发生记录、已审核的先后约束和适用剧本原文核对关键条件。重访时比较本次新增事实与此前遭遇。相似描述、同一人物和骰点结果可以帮助定位。难以区分时，查看[相似遭遇核对](references/repeated-encounters.md)。

如果证据支持阶段内调查，继续在当前阶段主持。缺少会改变判断的事实时回查记录或澄清行动。依据支持调整阶段时，用 `run_skill_action` 调用 `prepare_progress`。`arguments` 填 `phase`、`reason`、`evidence`，可选 `correct_drift` 和 `open_questions`。把发生事实放在该操作的引用之前，再提交 `propose_turn`。记录关键事件时，在事实对象填已读的 `scenario_event`。
