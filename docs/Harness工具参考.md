# CoC Harness 工具参考

2026-11-10 · 正式导演协议 v9 · 独立审阅协议 v6 · DOC-002 / CHG-117

当前为场景导演 v47／审阅 v26。第 22 节说明 NPC 人物卡。第 21 节说明战后交接。第 20 节说明开战申请与战斗加载。第 19 节说明理智检定的自动损失。第 18 节说明输出格式与校验。第 17 节说明追加审阅和事实自动关联。第 16 节说明本回合的工具记录。第 15 节说明玩家正文的段落修正，第 14 节说明主房间数值变更。连续换场沿用第 13 节。前 12 节和旧启动记录供历史对照。

[交互式工具与 Skill 全览](../.local/agent_evaluations/exports/coc-tool-catalog.html) 支持搜索、按角色筛选、查看参数与完整 API 声明，以及在 Skill 和它开放的工具之间跳转。可在项目根目录运行 `venv\Scripts\python.exe -B -m evals.investigation_orders.export_tool_catalog`，按当前代码重新导出。

## 1. 工具、Skill 和程序各负责什么

| 层 | 职责 | 例子 |
|---|---|---|
| **工具** | 把一次可执行操作声明为工具名、用途和参数格式。Agent 选择何时调用并填写参数。 | `read_scenario` 读取一份资料，`check` 发起一项明骰。 |
| **Skill** | 用短描述帮助导演判断何时加载，正文提供主持步骤、判断依据、证据不足时的处理和预期结果。 | `critical_progress_check` 教导演区分本次新增事实和旧遭遇，再核对它们能否支持推进。 |
| **程序实现** | 解析参数、检查权限和版本、执行查询或规则、保存结果及提交状态。 | 规则程序从角色卡取数值并掷骰，结算程序校验关键先后及状态一致性。 |

工具操作的是当前房间、当前回合和已绑定的剧本版本。导演根据玩家意图、剧本和已发生事实作主持判断，程序把这些判断变成受校验的操作。

## 2. 导演工具清单

下表的**粗体参数**为必填项。列出的其余参数有默认值或可以省略，具体类型和限制以请求携带的 JSON Schema 为准。

### 2.1 常驻的 8 个工具

| 工具 | 参数 | 返回或下一步 |
|---|---|---|
| `find_scenario` | `collection`、`text`、`document`、`after`、`limit` | 浏览或筛选目录，默认查摘录。给 `document` 和 `text` 时，在指定文档里按字面查找。返回匹配项、可读取的引用或续查位置。 |
| `read_scenario` | **`ref`**、`start`、`limit`、`after_match`、`field` | 读取绑定版本的摘录、文档区间、定义或主持指引。用 `next_start` 续读，用 `after_match` 续查重复摘录的位置。返回内容和本次可引用的摘录。 |
| `runtime_history` | `after`、`definition`、`category`、`limit` | 查本局已经记录的事件，按序号翻页，可按剧本定义和事件类别筛选。 |
| `runtime_knowledge` | `character`、`after`、`limit` | 查角色获准知道的内容，默认当前调查员。程序核对房间和读取范围。 |
| `read_record` | **`ref`**、`field` | 查一条运行记录。可用 `npc/guardian` 这样的集合加标识，或已知的 `check-…`、`occurrence-…` 等记录引用。调查员状态从情境读取，单项数值由相应 Skill 提供。 |
| `check` | **`goal`**，从 `skill`、`attribute`、`luck`、`dice`、`san` 选一种；另有 `difficulty`、`bonus`、`penalty`、`opportunity` | 提交明骰方案并暂停。玩家同意后，程序取数、掷骰、保存结果并恢复导演。 |
| `propose_turn` | **`action`**、**`reply`**、`events`、`reply_from` | 提交本轮行动、拟记录事实、证据与玩家正文。程序暂存提案，结束这一轮导演调用并送交独立审阅。 |
| `load_skill` | **`name`** | 用首包目录中的名称读取对应 `SKILL.md` 正文。Harness 按房间能力决定下一次请求可提供的配套工具。 |

`check` 的难度默认 `regular`，另支持 `hard` 和 `extreme`。奖励骰、惩罚骰的参数范围均为 0–2。用 `san` 时依次填成功、失败的损失骰式。Pydantic 检查字段格式，Python 再检查检定种类是否恰好选了一项、参数组合是否合法、房间配置是否支持。

`propose_turn` 的 `events` 按顺序排列，可以放事件对象，也可以放本执行段准备好的操作引用。事件对象包含 `kind`、`text`、`evidence`，还可以带 `entities`、`scenario_event` 和 `move_to`。同一提案可以用 `e1`、`e2` 引用前面的事实。多条事实时用 `reply_from` 说明正文依据。纯复述且没有新事实或计算时，只需 `action` 和 `reply`。工具可以生成待审候选，提交状态由统一结算负责。

### 2.2 由 Harness 按需提供的 9 个配套工具

| Skill | 配套工具与参数 | 何时使用 |
|---|---|---|
| `critical-progress-check` | `prepare_progress`（**`phase`**、**`reason`**、**`evidence`**、`correct_drift`、`open_questions`） | 导演根据当前阶段和新增事实判断可能满足关键条件，或准备调整阶段时加载。返回待审操作引用，放进 `propose_turn.events`。 |
| `combat-sanity` | `combat_check`（**`kind`**、**`goal`**、`target`、`initiator`、`attack`、`response`） | 房间已配置遭遇时开放。支持 `combat_exchange`、`cause_sanity`、`advance_combat_round`。程序逐项确认独立明骰，规则要求的伤害或损失骰按规则自动执行。 |
| `resources` | `resource_check`（**`kind`**、**`goal`**、`target`、`points`）；`prepare_state`（**`kind`**、**`evidence`**，其余按操作填写） | 魔法值消耗、已配置的奖励，以及移动、物品转移、受众和状态变更等。程序按房间配置裁剪可选操作。`prepare_state` 返回待审引用，按导演给出的顺序随提案核对、提交。 |
| `memory` | `memory_sources`（`after_ref`、`limit`）；`memory_save`（**`items`**，每项有 `note`、`sources`）；`memory_read`（`summary_id`、`after_id`、`limit`） | 上下文服务支持派生记忆时开放。先读可整理来源，用本执行段拿到的短引用保存笔记，再按需回查。笔记作为带来源的辅助材料，结算证据仍引用实际记录。 |
| `investigator-value` | `read_investigator_value`（**`kind`**、**`key`**、`minimum`） | 回答明确的单项技能或属性问题。传 `minimum` 时只返回是否达标。普通检定由规则程序自行取值。 |
| 已加载且带参考资料的 Skill | `read_skill_reference`（**`name`**、**`ref`**） | 当实际情境需要正文链接的补充资料时调用。只能读取本执行段已加载 Skill 的 `SKILL.md` 中明确链接的 `references/` 文件。 |

`prepare_state` 的参数随 `kind` 变化。例如移动用 `location`，转移物品用 `target` 和 `destination`，披露用 `audience` 和 `text`。启用扩展玩法时还可准备数量、现金、时间和条件操作。程序从已保存状态取得当前地点、持有人、余额等前值，按候选操作顺序预演。

**按需披露以一次导演执行段为单位。** Harness 扫描项目内置目录中的 `SKILL.md`，从 YAML 头部读取标准名称和触发描述。正文提供主持流程，纯流程 Skill 也可以独立发现和加载。四项 Skill 另有 `references/`。记忆 Skill 的 `scripts/source_refs.py` 由 `memory_sources` 和 `memory_save` 在程序侧调用，模型获得处理结果。

```text
src_test/service/harness/skills/
└── memory/
    ├── SKILL.md
    ├── references/
    │   └── conflicting-accounts.md
    └── scripts/
        └── source_refs.py
```

以记忆 Skill 为例，首包只给 `memory` 的名称和描述。调用 `load_skill` 后收到正文，遇到说法冲突再用 `read_skill_reference` 请求 `references/conflicting-accounts.md`。参考资料用于主持方法，结算依据通过剧本和运行记录工具取得。

`TurnTools.available` 记录此房间可加载的 Skill，`TurnTools.active` 记录当前提供给模型的工具。Harness 对照房间配置和当前执行段选取工具，依原有权限、规则和结算校验执行。等待确认或进入审阅改稿后，新的执行段重新建立范围，已保存的检定结果由回合状态恢复。

### 2.3 剧本条件工具

`hidden_check` 只收一个必填参数 `rule`。当前阶段有已审核、随房间绑定版本发布，且已提供给本轮的暗骰条目时，该工具进入工具集合。导演结合条目的触发情境判断是否使用。程序校验版本、阶段和规则，直接执行并将结果留在主持侧。玩家正文的披露范围由条目和审阅共同约束。

导演的参数模型、描述和开放规则均在 [short_tools.py](../src_test/service/harness/short_tools.py)。工具到规则与结算的转换见 [short_actions.py](../src_test/service/harness/short_actions.py) 和 [director_actions.py](../src_test/service/harness/director_actions.py)。

## 3. 独立审阅与可选叙述的工具

审阅有单独的输入和 **9 个只读工具**。它拿到待审提案、相关原文、运行事实和已经保存的计算，再决定哪些资料需要补查。审阅的结论通过 JSON 输出契约返回。

| 审阅工具 | 主要参数 | 作用 |
|---|---|---|
| `scenario_index` | **`collection`**、`after_id`、`limit` | 浏览绑定剧本的分类目录。 |
| `scenario_definition` | **`definition_id`**、`field_path`、`start`、`max_chars` | 读阶段、事件、实体或先后约束定义。 |
| `scenario_overview` | **`section`**、`note_index`、`start`、`max_chars` | 读背景或主持指引。 |
| `scenario_excerpt` | **`excerpt_id`**、`start`、`max_chars`、`after_match` | 读已定位的原文摘录。 |
| `source_range` | **`document_id`**、`start`、`max_chars` | 读指定文档的一段原文。 |
| `source_search` | **`document_id`**、**`text`**、`start`、`limit` | 在指定文档里按字面定位。 |
| `runtime_history` | `after_sequence`、`definition_id`、`category`、`limit` | 读已经记录的回合历史。 |
| `runtime_record` | 普通分支为 **`collection`**、**`record_id`**、`field_path`、`start`、`max_chars`；`investigator_value` 分支为 **`collection`**、**`field_kind`**、**`key`**、`minimum` | 读检定、事件等单条记录，或在明确需要时核对当前调查员单项数值。 |
| `runtime_knowledge` | `character_id`、`after_id`、`limit` | 核对角色获知范围。 |

审阅工具还有可省略的 `kind`，其默认值与工具名一致。两个角色的同名工具也可能有不同参数，例如导演的 `runtime_history.after` 对应审阅的 `after_sequence`。各角色以该次请求的声明为准。

默认输出模式 `approved_source` 直接交付获批正文。显式使用 `model_rewrite` 时，叙述 Agent 只配 `narration_history`，可用 `after_ref`、`limit`、`max_chars` 分页读取本组受众共同有权获知的既往批准内容。可选的输出审阅接收材料和候选文本，工具列表为空。

[审阅循环](../src_test/service/harness/semantic_reviewer.py) · [只读查询参数模型](../src_test/domain/game/context.py) · [角色数值访问限制](../src_test/service/harness/investigator_context.py) · [可选叙述工具](../src_test/service/harness/narration_context.py)

## 4. 工具怎么定义并注入 Agent

1. **定义参数。** Python 用 Pydantic 类声明字段、默认值、枚举和长度限制。例如当前 `check` 用 `RequestCheck`，`load_skill` 用 `LoadSkill`。工具表把工具名映射到参数模型和用途描述。
2. **按回合选工具和指引。** 正式入口组装 `DirectorRunner`。每次执行段创建 `TurnTools`，加入 8 个常驻工具，再结合本轮提供的剧本条目决定是否加入暗骰工具。首包的 `references.skills` 来自本房间可用 Skill 的 `SKILL.md` 元数据，正文与参考资料分层加载。
3. **生成本次声明。** 每次请求前，导演用 `specs(scope.active)` 重新生成清单。它从 Pydantic 的 `model_json_schema()` 得到 `parameters`，移除仅供展示的 Schema 标题，保留字段约束。工具声明和语义情境分开传递。
4. **发给模型。** `CompatibleDirectorModel.respond(messages, offered)` 将各声明包装为 `{"type":"function","function":…}`，随 HTTP `/chat/completions` 请求顶层的 `tools` 发送。`messages` 包含提示、当前情境和这个执行段累积的调用及结果。
5. **接回调用并执行。** 模型通过 `tool_calls` 给出工具名和参数。适配器解析参数 JSON，Harness 按**该次请求已声明的清单**、参数模型和房间权限校验，然后调用相应 Python 服务。工具是否开放和操作是否获授权是两道检查。

`load_skill` 发送给模型的单项声明如下。程序根据房间配置计算可加载范围，并通过 `references.skills` 告诉导演可用的名称和触发描述。

```json
{
  "type": "function",
  "function": {
    "name": "load_skill",
    "description": "按名称读取对应主持 Skill 的 SKILL.md 正文。",
    "parameters": {
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "name": {
          "type": "string",
          "pattern": "^[a-z][a-z0-9_.-]{0,95}$",
          "description": "填写 references.skills 中的 Skill 名称。"
        }
      },
      "required": ["name"]
    }
  }
}
```

[正式入口装配](../src_test/adapter/runtime_services.py) · [导演执行循环](../src_test/service/harness/director_runner.py) · [HTTP 模型适配器](../src_test/infrastructure/llm/director_model.py)

## 5. 结果怎么回到 Agent

```mermaid
sequenceDiagram
    participant H as Harness
    participant A as 导演 Agent
    participant P as Python 服务
    H->>A: messages + 当前 tools
    A-->>H: tool_calls，例如 load_skill
    H->>P: 核对房间范围并读取 Skill
    P-->>H: 完整主持指引
    H->>A: 已有 messages + 工具回包，tools 加入新声明
    A-->>H: 调用新增工具或提交提案
```

普通查询的调用和回包用同一个 ID 对应。下面是简化的协议示例，使用示意 ID 和文本。

```json
[
  {
    "role": "assistant",
    "content": "",
    "tool_calls": [
      {
        "id": "call_demo",
        "type": "function",
        "function": {
          "name": "read_scenario",
          "arguments": "{\"ref\":\"ex_demo\"}"
        }
      }
    ]
  },
  {
    "role": "tool",
    "tool_call_id": "call_demo",
    "content": "{\"status\":\"ok\",\"result\":{\"text\":\"示例摘录\",\"evidence\":[\"ex_demo\"]}}"
  }
]
```

- **普通查询和 Skill 加载。** Harness 顺序执行同一回复里的多条调用，收集回包后续接模型。`load_skill` 返回 `SKILL.md` 的 Markdown 正文，配套工具通过下一次请求的 `tools` 声明。只有正文链接的资料才允许通过 `read_skill_reference` 单独读取。同一批调用仍按该批发出前的清单校验。
- **明骰确认。** `check` 让导演执行段停在 `waiting_input`。玩家同意后，程序从保存的计划继续，给玩家显示骰点，并将保存的结果放进重新组装的导演情境。玩家取消的步骤记录为取消。回放中可在申请节点看到程序侧状态，并在恢复后的模型输入看到实际结果。
- **回合提案。** `propose_turn` 成功后进入 `draft_ready`，Harness 把候选交给独立审阅。独立审阅可查询资料并给出结论。审阅通过后由结算服务校验和提交。
- **查询引用与证据。** 目录或搜索回包的文档 ID、游标用于查找，摘录回包的 `evidence` 用于引用。程序将证据解析为本轮已见的原文、已发生记录或检定结果。阶段和关键事件还要符合已确认的先后约束。

## 6. 怎么核对本次请求到底给了哪些工具

在回合流图中点「展开逐次调用」，选择某个**模型节点**，展开「模型输入 · 工具定义」。再点旁边的**工具节点**，可看实际入参和结果进入了哪次模型请求。

守墓人「关闭思考 · 已签收」是导演 v7 的回放。**#18 导演请求**带 8 个常驻工具。**#24 独立审阅请求**带 9 个只读工具，模型在这一回复里选择了两个摘录查询和一个检定记录查询，三个回包一起进入 **#25**。回放因此可以分别核对「程序给了哪些工具」和「Agent 实际用了哪些工具」。[本地回合流图](../.local/agent_evaluations/exports/coc-turn-flow.html)

在项目根目录也可以直接打印正式导演的 8 个常驻定义，供核对字段和默认值。

```powershell
.\venv\Scripts\python.exe -B -c "import json; from src_test.service.harness.short_tools import PACKAGED_BASE, specs; print(json.dumps(specs(PACKAGED_BASE), ensure_ascii=False, indent=2))"
```

条件工具的最终清单取决于房间和本执行段加载的 Skill。以对应模型节点里的实际声明为准。早期回放保存各自的协议版本，可能显示 `calculate_check`、`request_check_confirmation` 和 `propose_settlement` 等历史名称。[架构与版本边界](./方案B_Agent导演中心修订.md) · [施工记录](./项目施工文档.md)

## 7. v10 拆分对照版

[v10 交互式工具与 Skill 目录](../.local/agent_evaluations/exports/coc-tool-catalog-v10.html) 可以用 `venv\Scripts\python.exe -B -m evals.investigation_orders.export_tool_catalog --director-version 10` 重新生成。正式入口使用 v9。v10 用于比较原子接口和实际模型交互。

| Skill | 相关操作 |
|---|---|
| `transactions` | `prepare_item_transfer`、`prepare_payment`。付款仅在扩展玩法房间开放。一笔交易的付款与交付放在同一提案。 |
| `knowledge-sharing` | `prepare_disclosure` 交付文本，`prepare_knowledge_grant` 登记获知。两项都明确角色和实际来源。 |
| `scene-state` | `prepare_time_advance`、`prepare_condition_change`、`prepare_npc_move`、`prepare_world_location`、`prepare_state_value`。调查员移动使用常驻提案中的 `move_to`。 |
| `rule-resources` | `spend_magic`、`claim_reward`。房间须有奖励策略才开放 `claim_reward`。 |

分别在同一扩展房间加载一个 Skill，v9 `resources` 新增工具声明占 3,033 字符，v10 的交易、线索分享、场景状态、规则资源分别新增 1,727、1,329、2,584、604 字符。此处计算实际生成的紧凑 JSON，包含该 Skill 开放的参考资料工具声明。多个 Skill 可以在一个执行段累积开放。字符量只用于比较声明体积。实际缓存命中和费用需要 DeepSeek 响应的 `prompt_cache_hit_tokens`、`prompt_cache_miss_tokens`。 [DeepSeek 缓存说明](https://api-docs.deepseek.com/guides/kv_cache/)

## 8. v11 固定工具与 Skill 内程序操作

在 [v11 交互目录](../.local/agent_evaluations/exports/coc-tool-catalog-v11.html) 点开 Skill 可查看对应程序操作和参数。导演从执行段开始收到 9 个常驻工具。有剧本授权暗骰时，首包也提供 `hidden_check`。加载 Skill 不改动本执行段的工具声明。

1. `load_skill` 读 Skill 正文，结果带本房间可用的操作名。读正文链接的参考资料时用同一工具传 `name` 和 `ref`。
2. 根据正文填 `run_skill_action` 的 `action` 与 `arguments`。同一回复里的多个操作可批量提交，调用之前须已经收到相应 Skill。程序按房间授权和单项参数契约执行注册的 Python 服务。
3. `propose_turn` 提交发生事实、相关操作引用和正文。程序送独立审阅，批准后统一结算。

例如 `scene-state` 里，只有时间影响规则时才准备推进时钟。`source_event` 填已读的发生记录，或提案中放在操作前面的本轮事实 `e1`。

```json
{"action":"prepare_time_advance","arguments":{"minutes":5,"source_event":"e1"}}
```

目录可用 `venv\Scripts\python.exe -B -m evals.investigation_orders.export_tool_catalog --director-version 11` 重新生成。v9 是正式入口，v11 可在 `assemble_harness` 显式选择。旧回合按已保存的版本恢复。

## 9. v12 记忆脚本与明骰确认续接

[v12 交互式工具与 Skill 目录](../.local/agent_evaluations/exports/coc-tool-catalog-v12.html) 支持展开脚本入参、调用示例和参考资料。可运行 `venv\Scripts\python.exe -B -m evals.investigation_orders.export_tool_catalog --director-version 12` 重新生成。

v12 通过 `assemble_harness(..., director_semantic_version=12)` 启用，沿用 v11 的 9 个常驻工具，并加入常驻 `run_script`。加载 `memory` 后，导演用 `filter_memory_sources` 代替原来的 `memory_sources`。脚本每次处理程序已授权的一页正式来源。筛选词匹配原文，`limit` 限制当前返回条数，`after_ref` 接上一次的 `next_cursor`。

```json
{"script":"filter_memory_sources","arguments":{"text":"钥匙","limit":3}}
```

结果包含 `items`，每项给出可读正文与短引用。存在后续记录时会有 `next_cursor`。保存派生笔记仍用 `run_skill_action` 调 `memory_save`，由程序核对短引用对应的原始来源。加载其他 Skill 或调用脚本时，工具清单维持当前执行段的声明。

普通明骰的确认流程可在同一工作进程继续原工具对话。确认后，导演收到对应工具 ID 的实际计算结果或取消结果。其余情况重建当前语境。评估可用 `reuse_confirmation_prefix=False` 对照同版的重建请求。

## 10. v13 的 Skill 加载

[v13 交互式工具与 Skill 目录](../.local/agent_evaluations/exports/coc-tool-catalog-v13.html) 展示每项工具的参数和导演实际看到的指引。通过 `assemble_harness(..., director_semantic_version=13)` 试用。可用 `venv\Scripts\python.exe -B -m evals.investigation_orders.export_tool_catalog --director-version 13` 重新导出。

1. 首包用 `<available_skills>` 提供本房间可用的名称与短描述。导演自行判断哪项指引适用。
2. 调用 `skill`，只填 `name`。例如 `{"name":"memory"}`。完整正文和可用资源提示放在 `<skill_content>` 中，随工具回包追加。
3. 收到正文后，根据情况用 `read_skill_reference` 读取正文链接，用 `run_action` 执行受控 Python 操作，或用 `run_script` 执行已注册脚本。

执行段内固定提供 11 个常驻工具。暗骰仍按剧本条件提供。8 个 Skill 指导 16 项 Python 操作和 1 个注册脚本，房间条件决定具体可用范围。玩家的角色输入按原有渠道进入导演语境，Skill 加载由导演决定。[DeepSeek Harness 加载机制](https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/skill/tool-skill#what-the-model-gets)

## 11. v14 全量 Skill 目录

[v14 交互式工具与 Skill 目录](../.local/agent_evaluations/exports/coc-tool-catalog-v14.html) 展示全部 8 项指引和各项操作的适用范围。可通过 `assemble_harness(..., director_semantic_version=14)` 试用。

首包列出全部 Skill 的名称和短描述。正文与参考资料继续按需读取，11 个常驻工具保持固定。例如，普通房间可以加载 `combat-sanity` 并查阅配套资料，`combat_check` 仍要求房间配置高级遭遇规则。程序以 Skill 回包列出的本房间可用操作与脚本为准。

## 12. v15 导演提示与 Skill 目录

[v15 工具与 Skill 目录](../.local/agent_evaluations/exports/coc-tool-catalog-v15.html) 对应独立的[导演系统提示](../src_test/service/harness/prompts/director_v15.md)。通过 `assemble_harness(..., director_semantic_version=15)` 试用。

- 系统提示负责主持角色、证据与进度、玩家确认、披露和回合交付。
- 场景、玩家原话和已确认事实沿用独立场景包。
- 八项 Skill 的目录置于 `<system-reminder>` 中。如何选用与加载只在目录中说明一次。
- 单个工具的字段和用法见工具声明。需用到的具体裁定与房间执行能力由 Skill 回包提供。

提示中保留 JSON 回合提案要求，以匹配当前 Chat Completions JSON 模式。[DSH 提示词职责](https://github.com/deepseek-ai/deepseek-harness/blob/master/.agents/notes/implemented/architecture/2026-07-05-prompt-variables-and-tool-guidance-ownership.md#tool-guidance-ownership) · [DeepSeek JSON 输出](https://api-docs.deepseek.com/guides/json_mode/)

## 13. 场景v35：已访问跨越目录、路径查询与端点条件更新

CHG-261增加v33路线能力，CHG-262以v34将目录纠正为已访问集合。CHG-265使用导演v35／审阅v22应用用户总修订2改稿；只修正导演工具名find_scene_routeh笔误，审阅文字原样。专职条件Agent恢复原v2完整两场景提示，新调用只更新实际起点/最终落点。Markdown正文说明、F/P编号、检定确认和统一结算保持；旧版本保留历史profile，不静默覆盖已有工作。

### 13.1 首包目录与已访问状态

相邻场景继续按当前位置的有向连接注入名称、行程要求和进入条件，当前位置离开条件也保留。新增“可跨越访问的场景”只传场景名称与简述，计算为：

```text
全部本局已访问场景 − 当前场景 − 已列出的邻接场景
```

只列本局实际已访问的远端场景，未访问场景不进入这份目录；差集为空时，数据键、专用标记与整段首包文字都省略。邻接按当前位置已有的有向出边计算，不先推断条件是否满足；即使邻接地点未访问，也继续留在原邻接目录供初访判断。简述取对应location实体description的前180字符，不展开各远端场景材料或条件。导演先按语义查邻接目录，找不到对应或语义相近的目的地时才使用这部分；程序不以关键词替导演识别玩家意图。过去访问不表示本轮仍可进入、知道全部秘密或已经再次抵达。

每个本局副本场景增加visited布尔值，新局只有实际开局位置为true，其他为false。成功批准并保存的实际移动才更新访问状态；读材料、路径查询、计划和未批准候选都不算访问。不可变剧本、拆解输出及已确认来源不增加该运行字段。老副本缺少字段时保留原序列化与摘要，读取实际角色位置和已保存settlement_receipt中的移动端点恢复集合；不凭事实简述中的地名推断到访，也不在查询时写回旧副本。

### 13.2 find_scene_route

工具只接受目标的完整登记场景名，起点从当前存档读取：

```json
{"scene_name":"丙地"}
```

以下为假设甲、乙、丙三个场景的返回示例，不是实际剧本条件：

```json
{
  "route_ref": "route-a12b34c56d78e90f12345678",
  "path": ["甲地", "乙地", "丙地"],
  "segments": [
    {"from":"甲地", "to":"乙地", "exit_condition":"无条件离开", "entry_condition":"无条件进入", "travel_requirement":"沿现有道路前往"},
    {"from":"乙地", "to":"丙地", "exit_condition":"道路保持畅通", "entry_condition":"需有实际许可", "travel_requirement":"经过登记的门廊"}
  ],
  "instruction": "仅为路线与当前条件，不表示已获许可或抵达。按需补读材料；提案填写route_ref，scene_after只能为实际走到的本路线地点。"
}
```

程序在当前本局connections上按有向边寻找一条最少跳数的候选路线，最多64个场景。中间节点必须已访问；它不比较路线语义优劣或判断文字条件是否成立。导演按本目录调用时，目标来自已访问集合。本轮只纠正目录范围，底层查询仍未增加“终点必须已访问”的硬校验；这是目录筛选与查询算法的区别，不将未展示的未知场景算成已访问。无可用路径就返回明确的查询失败，不补造通路或故事障碍。该工具不执行移动、不发放许可，也不替代read_scenario读取目的地人物及线索材料。路线引用绑定本轮、当前位置、调查员、状态版本和副本摘要，并保存在导演工作记录中；依据改变需重查，不能自行填写路径或伪造引用。

### 13.3 提案、审阅、条件更新与保存

跨越提案继续用settlement.scene_after表示实际结束场景，并附settlement.route_ref。直邻移动和原地行动可省略route_ref。若查询到甲→乙→丙而实际上停在乙，结束场景填乙，程序只展开甲→乙；未走完的乙→丙不进入移动、审阅实际路线或条件更新。查询或计划后未出发，保持原地。

程序生成有序move_character步骤和私有scene_path，独立核验每条连接、实际步骤与路径一致、当前起点及中间节点访问状态。审阅输入在候选后附“本轮连续场景转换”，逐段展开离开、进入和行程要求，采用本局更新前条件；F、P、玩家原话、真实检定、位置预演和材料仍按原机制核对。审阅不负责修改条件，查询成功及过去访问也不能代替本次许可。

通过后由已有专职条件Agent只评估实际起点和实际最终落点的进入/离开条件，evaluations恰好两项。A→B→C时，条件输入scenes只列A/C，不将B纳入更新；若实际停在B则只列A/B。中间B仍参与逐段通行审阅、实际移动及访问保存。条件Agent收到已批准的完整事实/步骤供判断，但不能因此输出中间场景结果；多报B、漏报实际终点或引用未提供来源都拒绝。无变化保持原文，原地行动不调用条件模型。程序保存visited，模型不得提交它。

条件审计只写实际端点两项，访问状态仍按全部实际移动保存；两者与位置同一事务提交，审阅退回或条件结果错误时不提前移动。条件失败重试复用已批准候选和审阅，不重复导演/移动。历史33/34已存审阅21及条件v3工作按原范围/原提示/累计次数恢复，可继续保留其旧三场景审计；这不是新35的默认行为。原条件v2/v3文件均保留原字节。

完整实际提示见[v35导演用户稿](../src_test/service/harness/prompts/director_scene_routes_user.md)、[v22审阅用户稿](../src_test/service/harness/prompts/review_scene_routes_user.md)、[原条件Agent v2](../src_test/service/harness/prompts/scene_condition_agent_v2.md)。工具描述见short_tools.py中的ROUTED_SCENE_TOOLS，首包文字见input_sections.py。历史v33/v34导演、审阅21、条件v3及更早提示不覆盖。

CHG-263提供[三份全文可编辑稿](./设计草图/F007c/scene-travel-prompt-edit.html)，本机保存地址为http://127.0.0.1:5128/scene-travel-prompt-edit.html。支持单份/全部保存、刷新恢复和下载；独立草稿位于.local/test_results/scene_travel_prompt_editor_20261129/user-edits.json，基线及源指纹在同目录plan-data.json。保存不自动替换运行提示，页面直接以文件打开时仍可编辑和下载，持久保存使用本机服务地址。核验见施工V-367/LOG-654—655。

CHG-265应用后另建[当前已应用全文编辑稿](http://127.0.0.1:6758/scene-travel-prompt-edit-current.html)，源文件为上述两个用户稿及原v2，保留IME兼容处理。新稿位于.local/test_results/endpoint_conditions_20261129/{plan-data,user-edits}.json，原修订2用户稿及5128旧编辑页保留，不自动改写其第三份历史v3文字。后续编辑保存仍只保存草稿。

### 13.4 启用和验证边界

以下为 CHG-265 当时的部署记录。当前可启动版本见[版本管理表](./版本管理表.md)。

新正式场景包装配自动选择v35；本机启动器支持显式--harness-version 35，默认值仍为30。显式31/32/33/34继续可用，已有回合按原profile恢复并保留累计消耗；新增代码不会将旧暂停回合自动改成v35。CHG-266随后按明确授权重启scene27为35/22/原条件v2，旧未结算失败经既有stop接口保留，再以相同原话建立新测试轮；SP-001及默认保存点保持。

CHG-261完成原路线程序检查，CHG-262进一步核验已访问目录、远端未访问隐藏、空段省略、邻接初访保留、首包提示一致和34恢复33原输入/累计消耗。未调用真实游戏模型或执行真实SQL场景结算，不能将替身审阅通过当作模型语义验收。普通连续通行已接线；需依赖中途真实位置的战斗等规则仍应先结束于实际前缀，未新增任意中途战斗的自动内部结算。见[施工V-365/366及LOG-649起](./项目施工文档.md)。

CHG-265完成113项相关程序检查，验证新端点输入/两项结果/端点审计、中间条件保持、完整/部分路径审阅与访问、错误结果原子拒绝/接续、原地无额外调用，以及旧34/21/v3恢复。实际用户稿/原v2选择、旧31/33/34指纹和独立编辑页完整源文/持久保存一并核对；真实模型及真实SQL连续结算未测，原游戏房未重启或迁移。见施工V-369/LOG-659—661及私有endpoint_conditions_20261129/verification.json。

CHG-266补充一例原房真实模型/SQL/客户端验证：同一新轮在原配置连接恢复后，find_scene_route查询金博尔宅并补读opening，实际两跳墓碑旁→公墓→宅子；审阅收到两跳并approve，条件Agent只输入/返回墓碑旁和宅子，公墓条件保持。单次结算后状态22/副本8，三个任务含发布均成功，浏览器显示金博尔宅和最终正文。新轮累计6次请求含此前2次未发送TLS失败，本次恢复后成功调用导演2/审阅1/条件1；旧210调用和591运行文件保持，没有调高限额或改代理。仅该单例通过，不扩展为所有路径/剧情验收。见施工V-370/371、LOG-662—666及私有return_house_20261129/verification.json。

## 14. 主房间数值变更

CHG477 · 导演 v36，审阅 v23。剧情导演根据已发生的事实决定改谁的哪项数值。需要先检定的行动沿用原有检定与玩家确认。程序根据结果处理数值，审阅通过后随本轮一起保存。

### 使用方法

先调用 `skill` 加载 `scene-state`。再调用现有的 `run_action`，例如本轮有依据扣除两点生命值时，传入以下参数。

```json
{
  "action": "modify_value",
  "arguments": {
    "target": "当前调查员",
    "field": "生命值",
    "operation": "add",
    "value": -2,
    "reason": "落石伤害实掷为 2。"
  }
}
```

| 参数 | 含义 |
|---|---|
| target | 当前调查员、世界、本房 NPC 或物品名称。名称重复时用具体实体 ID。不能改其他玩家的卡或其持有的物品。 |
| field | 记录中的字段键，或程序识别的中文名。生命值可填 HP，魔法值可填 MP，理智可填 SAN。自定义变量使用原键。 |
| operation、value | add 使用有符号增量，set 使用目标值。整数字段要求整数。 |
| reason | 此次变化的具体原因，供审阅核对。 |
| 关联事实 | 从 v39 起由程序自动绑定本轮事实，无须填写。 |

### 返回与保存

- 查到已有数值后，返回 `prepared_not_applied` 和 `ref`。把引用填入 `propose_turn.operations`，并提供事实与相应依据。多项变更按引用顺序预演。审阅可见目标、字段、前后值、变化量或指定值及原因。未引用或退回的方案均不写入。
- 没有角色、没有这项数值或原值为非数值时，工具外层返回 `ok`，结果为 `skipped`，不返回 `ref`。可以继续描述有依据的剧情后果，例如路人跌坐在地。无需重复调用、创建人物卡或推断剩余 HP。其他有效操作照常送审。
- 目标重名、无权修改、整数项传了小数、重复处理规则已结算的资源等会被拒绝，按回包纠正。审批后仍需在同一笔事务中核对当前值和计算结果。

### 字段来源

调查员更新本局卡的当前生命值、魔法值、理智、幸运、属性和技能，保留开局卡。NPC 使用原有数值变量或已有的 vitals、attributes、skills 组。已配置单次交锋的 NPC 生命值以该交锋记录为准。物品支持数量和已登记的数值变量，世界支持已有数值变量。角色卡数值和物品数量最低为零，已明确配置的生命上限参与计算，自定义计数器允许负值。

本操作只调整数值。命中、伤害骰、重伤和其他规则判定仍由原有规则流程负责。付款、物品转交和推进时间仍使用各自的操作。普通开关或文字继续用 `prepare_state_value`，旧入口传入数值按已有记录的 `set` 处理。

[工具参数](../src_test/service/harness/atomic_tools.py) · [导演指引](../src_test/service/harness/skills_v11/scene-state/SKILL.md) · [数值解析和计算](../src_test/service/value_service.py) · [结算](../src_test/service/settlement_service.py) · [专项测试](../tests/test_modify_value.py)

## 15. 玩家正文的段落修正

CHG480 · 导演 v37。工具 JSON 解码后，在每一版场景提案的 `reply` 字段校验时修正自然段间重复转义的 `\n\n` 或 `\r\n\r\n`。若同一正文确实修正了段落，也会去掉成对、末尾有句末标点的台词引号前的多余反斜杠。保留单个字面换行标记、常见文件路径、行内代码和围栏代码。无需对整个正文再次进行 JSON 解码。

修正后的正文用于独立审阅、结算和玩家收件。此处理只应用于新提案，原始玩家输入、事实摘要、旧消息与工具证据保持原样。前端仍按纯文本显示。

[实现](../src_test/service/harness/reply_text.py) · [专项测试](../tests/test_reply_paragraphs.py)

## 16. 同回合的工具记录

CHG482 · 导演 v38。同一回合改稿时沿用已加载的 Skill、待结算操作、已读依据和记忆来源。程序保留原操作编号和准备时绑定的实体。导演只需在 `propose_turn.operations` 里按顺序列出这一版采用的编号。

例如本轮提出扣 5 点生命值，审阅认为应扣 2 点。导演用正确参数重新调用 `modify_value`，仅提交新编号。若只修改文字，原编号可直接复用。取消扣血则省略该编号。准备、改稿和恢复都不会扣血。每份提案仍须校验引用和规则，按所选操作预演，最终批准后统一保存。

正常改稿的工作对象只在当前审阅循环内复用。等待玩家、服务暂停或进程更换时，同回合工作记录中的 `tool_state` 保存必要的技能名、操作参数、上版选用编号和记忆来源，原有 exposure 记录已提供的依据。恢复时检查角色、房间、回合、剧本、状态版本与导演身份，按当前技能声明重建可用工具，校验操作编号。不重放工具，不重新掷骰。重建输入时列出可复用的操作和参数，命中检定前缀时沿用原消息。游戏回合完成或明确放弃时，同一事务移除临时记录，正式回执、检定和审阅记录仍保留。

v38 当时使用独立审阅 v23。当前审阅见下节。

[状态恢复](../src_test/service/harness/turn_scope.py) · [导演执行](../src_test/service/harness/director_runner.py) · [改稿与接续回归](../tests/test_turn_scope.py)

## 17. 追加审阅与事实自动关联

CHG484 · 主房间导演 v39、审阅 v24。以下两次审阅发生在同一玩家回合。

| 请求 | 已有消息 | 本次追加 |
| --- | --- | --- |
| 导演提交初稿 | 导演系统指引、首包、玩家原话、本轮读取与操作回包 | 调用 `propose_turn` 提交第一版 |
| 审阅第一版 | 复制上述导演消息，保留第一版工具调用 | 程序回包给出 F1、P1、位置、实际检定和操作预演。末尾以用户消息临时指定审阅职责 |
| 导演改稿 | 返回第一版调用处 | 工具回包只给出退回状态与修改意见。导演按需补读、重新准备或复用操作，提交第二版 |
| 审阅第二版 | 复制最新导演消息，含改稿意见和补读结果 | 程序给出第二版预演和本次审阅任务。第一版审阅任务与审阅回复不拼进来 |

两个请求共用导演的模型、系统提示和工具声明，审阅保留自己的输出限额。审阅分支只接受裁定 JSON，误发工具请求时按格式错误处理。即使两次请求具有相同前缀，供应商也未必命中缓存。

- 导演提交 `settlement.facts`、`settlement.scene_after`、`reply` 和最终选用的 `operations`。普通事实可独立写入历史。程序只为通过审阅的结果落账，不把整批已读材料挂在每条事实上。
- 数值、时间、状态和交易自动关联本轮事实。真实检定单独关联程序结果。跨场景路线、事件定义、发生先后、受众与分享指定旧记录仍按对应规则核验。
- 同回合内存前缀可复用。换进程或失去前缀时用首包、已保存的工具输入输出和有效操作重新组织上下文，不重放副作用。程序不保存模型的推理字段，结算后释放临时工具数据。
- v38 未完成回合不跨版接续。场景条件仍由原有专用 Agent 处理，存储版本 31。

[审阅输入](../src_test/service/harness/review_packet.py) · [只读审阅](../src_test/service/harness/semantic_reviewer.py) · [专项验证](../tests/test_append_review.py)

## 18. 审阅输出与程序校验

CHG489 · 主房间导演 v40、审阅 v25。沿用第 17 节的追加审阅流程。每份待审稿只在[审阅结果](../src_test/service/harness/prompts/review_scene_free_play.md#审阅结果)中说明一次格式。模型收到四种裁定示例，程序保留完整的 `review.schema.json` 和原校验逻辑。

| 裁定 | 说明字段 | 对应行为 |
| --- | --- | --- |
| approve | summary | 通过后继续结算检查 |
| revise | feedback | 将意见交回导演改稿 |
| reject | feedback | 拒绝该提案 |
| uncertain | feedback | 无法裁定，返回需要依据 |

说明字段均为去除两端空白后长度 1 至 2,000 的文本。每次输出仅使用该裁定对应的一个说明字段。模型若调用工具或返回无法解析的裁定，程序在原有预算内要求重新返回，禁止执行审阅工具。校验未通过时不能自动批准。

[审阅输入](../src_test/service/harness/review_packet.py) · [解码校验](../src_test/service/harness/review_items.py) · [协议错误重试](../src_test/service/harness/semantic_reviewer.py) · [专项测试](../tests/test_append_review.py)

## 19. 理智检定与自动损失

CHG491 · 主房间导演 v41、审阅 v25。导演在 `check` 中填写 `san`，依次指定成功与失败时的损失。玩家确认后，程序完成百分骰检定并计算对应损失。示例中填写 `["1", "1d3"]`，初始理智 55，百分骰 70，失败后自动掷出 1。

> 理智检定（成功损失 1，失败损失 1d3）；已自动掷损失骰 1d3，骰点 [1]，计算损失 1 点；理智值 55 → 54（实际损失 1 点）；已计算完毕，审阅通过后自动生效；本次理智损失无需另掷或手动扣除。

导演收到的结果同时包含百分骰点数、成败和等级。审阅可从本轮工具记录和结算预演核对同一损失。固定损失和大失败取最大值均注明未掷损失骰。理智最低为零，事实与正文按实际变化记载。独立 `dice` 可用于其他另有依据的掷骰。

[四种结果与复测边界](./验收报告/CHG491_理智检定自动损失验证.md)

## 20. 剧情提案申请战斗

CHG507 · 导演在 `propose_turn` 的 `settlement` 中填写 `combat`。只接受布尔值，省略等同于 `false`。本轮申请必须与当前地点一致，不能同时结案。F 区分已发生的后果和待判定的动作。以下为示例，具体触发以本局实际行动和对应剧本分支为准。

```json
{
  "settlement": {
    "facts": "林岚强闯后门，守卫挥拳持续拦截。第一拳的命中和伤害尚未判定。",
    "scene_after": "诊所",
    "combat": true
  },
  "reply": "你刚推开后门，守卫已横身挡住去路，一拳朝你的肩膀挥来。"
}
```

追加审阅看到本版是否申请战斗。退回后新版本必须重新表达开战意图。只有最终批准且存档的版本可以产生请求。入口正文送达后，独立加载 Agent 只返回配置 JSON，工具数为 0。详细边界见[验收记录](./验收报告/CHG507_剧情开战与战斗加载.md)。

- [导演触发提示](../src_test/service/harness/prompts/director_scene_routes_user.md)
- [追加审阅提示](../src_test/service/harness/prompts/review_scene_routes_user.md)
- [独立加载提示与校验](../src_test/service/combat_loader.py)

## 21. 主房间战斗结束和剧情续接

战斗导演仅在行动模式的 `finish_combat_reply` 中申请结束。此时传 `end_combat=true`、`facts`（1 至 700 字）和 `reply`。其余回复省略 `facts`。具体契约见 [combat_ending.py](../src_test/service/combat_ending.py)。结束审阅在本版消息后追加终局状态和任务，只接收通过或带意见的退回，不执行工具。

保存后，`runtime_history` 和 `read_record` 可查所属剧情回合的战斗记录。系统立即以最新状态和战斗结尾启动剧情续接，沿用 `propose_turn` 提案与剧情审阅，自动续接不得再次申请战斗。详见 [验收记录](./验收报告/CHG508_战斗结束与剧情续接.md)。

## 22. 已登记 NPC 的战斗卡

[数值与复战](./验收报告/CHG509_NPC人物卡与复战.md)沿用现有工具。加载 Agent 只为提示“需选模板”的参战者选择模板。已登记 NPC 在终局审阅通过后保存战斗数值。剧情使用 `modify_value` 修改已有记录，复战读取最新状态。临时人物只在战斗中使用。
