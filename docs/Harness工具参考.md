# CoC Harness 工具参考

2026-11-10 · 正式导演协议 v9 · 独立审阅协议 v6 · DOC-002 / CHG-117

下文第1—12节保留历代正式工具说明，不代表当前实例的挂载。2026-11-29连续换场当前代码为场景导演v35／审阅v22，应用用户改稿并恢复原两场景条件Agent，见第13节；CHG-266已在原scene27/15799启用该配置，实际返家单例完成，当前金博尔宅/状态22。旧v31失败记录保留。`check` 参数随已保存的工具版本选择，请参阅[检定确认与叙事节奏](./检定确认与叙事节奏.md)。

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

新正式场景包装配自动选择v35；本机启动器支持显式--harness-version 35，默认值仍为30。显式31/32/33/34继续可用，已有回合按原profile恢复并保留累计消耗；新增代码不会将旧暂停回合自动改成v35。CHG-266随后按明确授权重启scene27为35/22/原条件v2，旧未结算失败经既有stop接口保留，再以相同原话建立新测试轮；SP-001及默认保存点保持。

CHG-261完成原路线程序检查，CHG-262进一步核验已访问目录、远端未访问隐藏、空段省略、邻接初访保留、首包提示一致和34恢复33原输入/累计消耗。未调用真实游戏模型或执行真实SQL场景结算，不能将替身审阅通过当作模型语义验收。普通连续通行已接线；需依赖中途真实位置的战斗等规则仍应先结束于实际前缀，未新增任意中途战斗的自动内部结算。见[施工V-365/366及LOG-649起](./项目施工文档.md)。

CHG-265完成113项相关程序检查，验证新端点输入/两项结果/端点审计、中间条件保持、完整/部分路径审阅与访问、错误结果原子拒绝/接续、原地无额外调用，以及旧34/21/v3恢复。实际用户稿/原v2选择、旧31/33/34指纹和独立编辑页完整源文/持久保存一并核对；真实模型及真实SQL连续结算未测，原游戏房未重启或迁移。见施工V-369/LOG-659—661及私有endpoint_conditions_20261129/verification.json。

CHG-266补充一例原房真实模型/SQL/客户端验证：同一新轮在原配置连接恢复后，find_scene_route查询金博尔宅并补读opening，实际两跳墓碑旁→公墓→宅子；审阅收到两跳并approve，条件Agent只输入/返回墓碑旁和宅子，公墓条件保持。单次结算后状态22/副本8，三个任务含发布均成功，浏览器显示金博尔宅和最终正文。新轮累计6次请求含此前2次未发送TLS失败，本次恢复后成功调用导演2/审阅1/条件1；旧210调用和591运行文件保持，没有调高限额或改代理。仅该单例通过，不扩展为所有路径/剧情验收。见施工V-370/371、LOG-662—666及私有return_house_20261129/verification.json。
