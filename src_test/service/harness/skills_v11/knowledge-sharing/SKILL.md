---
name: knowledge-sharing
description: 处理指定受众、多人同场或需要单独登记的获知信息。
---

# 线索分享与受众

区分说出口的内容、说话者的推测和实际听见的人。本轮给当前调查员的普通正文放在 `propose_turn.reply`。

用 `run_skill_action` 的 `action` 选择操作，`arguments` 填以下字段。

- `prepare_disclosure` 使用 `text`、`audience` 和 `sources`，交付获准文字给指定角色。
- `prepare_knowledge_grant` 使用 `text`、`audience` 和 `source_event`，为指定角色登记获知。

受众填角色引用列表，来源填已读发生记录或同一提案里在前的 `e1` 等编号。把操作返回的引用加入 `propose_turn.events`。主持时保留角色之间的获知差别。多人听见范围不清时查看[听见和分享](references/audience.md)。
