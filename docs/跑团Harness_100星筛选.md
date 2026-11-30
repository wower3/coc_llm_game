**可借鉴用于 CoC 的 Harness：100 Stars 与近期维护筛选**

核验日期：2026-10-27，北京时间。Stars 来自当日 GitHub API 的 stargazers_count，不是搜索引擎估算，也不是 Fork 或 Watch 数。

本轮按用户要求重新设定必要条件：

1. 有可以借鉴到 CoC 跑团的执行机制、状态控制或信息权限实现。普通角色聊天、骰子机器人、资料管理器和 UI 扩展不因热度高就算合格。
2. GitHub 至少 100 Stars。
3. 2026-04-27 至 2026-10-27 之间有实际源码提交；除 pushed_at 外，另外查询相关源文件的提交历史，不用修改说明文档或版本号来代替代码证据。

**通过用途与热度初筛的两个重点项目**

| 项目 | Stars | 已核验的相关源码提交（北京时间） | 与 CoC 的关系 | 推荐采用方式 |
|---|---:|---|---|---|
| [DiceFrame](https://github.com/diceframe/diceframe) | 136 | 2026-10-14 19:26，包含剧情进度和 CoC 骰子实现 | 明确提供 CoC 7e 风格 d100、奖惩骰，另有通用冒险图与条件门禁 | 优先参考其 Python 剧情图、条件求值与当前场景投影；单独验证 CoC 对接 |
| [WorldLines / NeonRP](https://github.com/LudicDynamics/WorldLines) | 105 | 2026-10-24 03:55，包含权限与百分骰规则实现 | 有 BRP 风格百分骰、理智工具、调查模板；不是完整 CoC 7e 规则实现 | 参考其公共 Python harness、秘密隔离和条件揭露；接入我们自己的 CoC 判定 |

两者符合“可借鉴用于 CoC”的范围，不等于已验证为可直接替换全部服务的完整 CoC 系统。

相关提交证据：[DiceFrame f58763b](https://github.com/diceframe/diceframe/commit/f58763bd0ca3657ea09ed2c1e849d0e8b04f8386)、[WorldLines 93ad17a](https://github.com/LudicDynamics/WorldLines/commit/93ad17a06baaa2c0809abc2efda2052f3101a853)。

1. **DiceFrame：对当前项目的直接参考价值最高**

检查快照：`03c6da6ef2237aa4f56690b465b684caf03190be`。仓库整体最新提交为 2026-10-27 00:18（北京时间），属于版本发布；表格单独采用已核验的实质功能代码提交日期。

不是仅凭 README 写着 CoC 判断适配性，源码中存在以下实现：

- `src/engine/dice_rules_coc.py`：CoC 7e 风格成功等级、d100、共享个位的奖励/惩罚十位骰。
- `src/adventures/gates.py`：结构化条件求值，例如世界事实相等、里程碑、目标状态和规则结果；多个条件为 AND。
- `src/adventures/progress.py`：active/completed 节点集合，通过条件决定后继节点是否开放，并拒绝完成未激活节点。
- `src/adventures/scene_context.py`：只提供当前/已知目标；玩家视图去掉内部 ID、条件和后续内容，GM 后继只标为候选，不宣称已解锁。
- `src/adventures/graph_v2.py`：公开/GM 可见性投影；隐藏节点和指向它们的连接不进入玩家视图。

本地独立组件实验（没有调用模型）：

| 输入状态或操作 | 实际结果 |
|---|---|
| `clue.tunnel_found=false`，完成墓地节点 | 隧道没有开放 |
| `clue.tunnel_found=true`，同一图与操作 | 隧道开放 |
| 隧道未激活时直接要求完成隧道节点 | 抛 ProgressError，拒绝 |
| 奖励骰最终候选为 100 和 30 | 选择 30，并按阈值 60 返回困难成功 |

对我们最合适的用法，是将通用图、条件和场景上下文概念接到现有 SceneService；把“获得酒瓶线索”“成功交付物品”等事实的写入绑定到已执行的动作和检定结果，而不是模型自由修改。

需要保留的限制：

- 其 CoC 定位仍是轻量/7e-inspired，不能由有百分骰推导为完整规则等价。
- `LegacyRulesetAdapter` 宣告支持 graph v2，但明确不支持其专业结构化意图路径。通用叙事运行时也不会执行所有 rules.* 条件；连接本项目的检定结果、SAN、物品等规则时需实现并验证 adapter，不能假设全部现成。
- 图中 GM 可见内容不等于叙述模型没有泄露能力；仍需验证实际提示构造、历史摘要和流式输出。
- 条件机制是否可靠，还取决于上游谁可以建立事实/里程碑。应防止模型自行把缺失前提设成已满足。
- 主项目为 AGPL-3.0，参考源码与直接集成源码要区分；不得把它按 MIT 代码处理。

代码证据：[CoC 判定](https://github.com/diceframe/diceframe/blob/03c6da6ef2237aa4f56690b465b684caf03190be/src/engine/dice_rules_coc.py)、[条件门禁](https://github.com/diceframe/diceframe/blob/03c6da6ef2237aa4f56690b465b684caf03190be/src/adventures/gates.py)、[节点推进](https://github.com/diceframe/diceframe/blob/03c6da6ef2237aa4f56690b465b684caf03190be/src/adventures/progress.py)、[场景投影](https://github.com/diceframe/diceframe/blob/03c6da6ef2237aa4f56690b465b684caf03190be/src/adventures/scene_context.py)、[旧规则适配器](https://github.com/diceframe/diceframe/blob/03c6da6ef2237aa4f56690b465b684caf03190be/src/rulesets/legacy_adapter.py)。

2. **WorldLines / NeonRP：更接近可以嵌入的 Agent Harness**

检查快照：`7c78b0a0f66984976421b5fff002f898ce97c6c8`。最新仓库提交为文档截图更新，因此维护条件采用权限与百分骰源码的 2026-10-24 提交。

项目将引擎、玩法包和产品分开。公共 NeonRP Python 引擎负责操作验证、权限、状态和提交，玩法包注册具体动作、变量与规则。

与 CoC 可借鉴性的具体依据：

- `neonrp/src/neonrp/packs/pct/`：BRP 百分骰调查包，在 rpg 包基础上替换骰子和裁判接口，增加独立 SAN 工具。
- `neonrp/src/neonrp/core/permissions.py`：文件路径 allow/deny 规则，deny 优先。
- `neonrp/src/neonrp/core/secrets.py`：秘密位于独立文件，索引跳过秘密目录；为非受众角色生成拒绝读取规则；通过 revealed_when 条件公开到实体，并写入揭露记录。
- 百分骰调查模板和测试覆盖人物状态、调查、理智及悬疑玩法。

本地独立组件实验（仅公共源码，`NEONRP_PRIVATE=off`）：

1. 创建只允许 GM 读取的隧道秘密，玩家被拒绝读取其文件。
2. 调查成功标志为 false 时，秘密不公开，普通地点文本中没有隧道。
3. 标志改为 true 后，揭露函数公开该秘密，地点文本包含隧道。

这证明其公开的秘密权限和条件揭露组件可独立工作；不是通过提示词假装有权限控制。

需要保留的限制：

- `pct` 当前规则明确来自 BRP：大成功等阈值与 CoC 7e 并不相同，不能原样替换现有 DiceService。我们应复用 harness，保持/完善自己的 CoC 规则层。
- GM/world-agent 默认仍能读取秘密；自由文本 judgment 条件还可交给模型裁定。要防止叙述抢跑，需要明确叙述模型的输入权限，不能只隔离 NPC 或玩家视图。
- 内置的泄露文本扫描与纠正不是“从未展示泄露内容”的保证。
- 仓库公开引擎为 Apache-2.0，WorldLines 产品为 AGPL，内容另有许可。PyPI 安装包还包含未公开的专有组件；本轮只确认公共源码的能力，不把专有计划/编排层当成可复制实现。
- 文件状态与我们的 MySQL 角色卡之间必须明确唯一写入源，避免两套属性或 SAN 不同步。

代码证据：[秘密控制](https://github.com/LudicDynamics/WorldLines/blob/7c78b0a0f66984976421b5fff002f898ce97c6c8/neonrp/src/neonrp/core/secrets.py)、[权限规则](https://github.com/LudicDynamics/WorldLines/blob/7c78b0a0f66984976421b5fff002f898ce97c6c8/neonrp/src/neonrp/core/permissions.py)、[百分骰规则](https://github.com/LudicDynamics/WorldLines/blob/7c78b0a0f66984976421b5fff002f898ce97c6c8/neonrp/src/neonrp/packs/pct/rules.py)、[规则包接口](https://github.com/LudicDynamics/WorldLines/blob/7c78b0a0f66984976421b5fff002f898ce97c6c8/neonrp/src/neonrp/packs/pct/pack.py)、[许可划分](https://github.com/LudicDynamics/WorldLines/blob/7c78b0a0f66984976421b5fff002f898ce97c6c8/neonrp/NOTICE)、[专有组件说明](https://github.com/LudicDynamics/WorldLines/blob/7c78b0a0f66984976421b5fff002f898ce97c6c8/neonrp/LICENSE-PROPRIETARY.md)。

**有热度，但没有作为本轮重点候选的项目**

| 项目 | 当日 Stars | 为什么不作为 CoC 核心 Harness 推荐 |
|---|---:|---|
| neuralinitiative/claude-dnd-skill | 169 | 有近期脚本更新和章节懒加载，但主体是 Claude Code 的 D&D 插件；需要较多 CoC 改造，未见可直接复用的统一剧情门禁。只作章节内容管理参考 |
| Sagesheep/NarrativeEngine-P | 108 | 有近期源码更新，长期记忆、规则检索和 mod API 可参考；没有确认专门的 CoC 规则执行层，不把支持任意骰面等同于支持 CoC |
| hewzhew/dsh-agent-rp | 215 | 近期有实际代码更新，角色认知与候选状态核验值得关注，但本轮未确认 CoC 判定和确定性剧情授权链路，暂列待核验 |
| SpicyMarinara/rpg-companion-sillytavern | 328 | 主要是角色扮演状态/UI 扩展，README 标记 DEPRECATED；不是我们要的受控剧情运行时 |

补充证据：[D&D 插件](https://github.com/neuralinitiative/claude-dnd-skill)、[NarrativeEngine](https://github.com/Sagesheep/NarrativeEngine-P)、[DSH Agent RP](https://github.com/hewzhew/dsh-agent-rp)、[RPG Companion](https://github.com/SpicyMarinara/rpg-companion-sillytavern)。

**上一轮六个候选的淘汰记录**

| 项目 | 当日 Stars | 新条件下的处理 |
|---|---:|---|
| livingshade/rpg-harness | 0 | 未达到 100，移出候选 |
| datashaman/ai-ttrpg | 0 | 未达到 100，移出候选 |
| Bobby-Gray/open-tabletop-gm | 61 | 未达到 100，移出候选 |
| kt3v/OpenDungeon | 1 | 未达到 100，最后 push 2026-04-10 也早于半年窗口 |
| atisharma/chasm | 16 | 未达到 100，移出候选 |
| salmonemp0w0/coc-ai-keeper-jp | 0 | 未达到 100，移出候选 |

旧项目的源代码审计仍可供技术参考，但不再维持原选型排名。

**建议下一步**

围绕同一个“墓地—守墓人—隧道”场景，比较两条可落地路线：

- 保留现有 Python 服务：参考 DiceFrame 的剧情图/条件/场景投影，将 MySQL 角色卡与既有 CoC 骰子结果接入受控事件。
- 验证独立的 Python harness：用 NeonRP 公共引擎建立最小调查包，接入我们的 DiceService，并隔离秘密数据和叙述输入。

两条路线的共同验收项是：玩家提到隧道、自称检定成功、提出假设、正常完成调查时，状态与公开内容分别如何变化。100 Stars 和近期更新是本轮筛选条件，不能替代这些实际验收。

验证边界：本次检索使用 8 组 GitHub 仓库查询并检查候选源码；没有完成市场穷尽检索，没有将两套完整产品部署为生产服务，没有调用真实模型，也未证明所有中文叙述都不会泄密。本地验证只覆盖文中列明的独立组件。
