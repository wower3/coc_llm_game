**AI 跑团 Harness 选型分析**

2026-10-27 二次筛选说明：用户新增“GitHub 至少 100 Stars，半年内有源码更新”的必要条件。本文六个项目均未达到 Stars 门槛，本文选型排名不再作为推荐依据；保留原源码审计结果供参考。当前推荐与核验记录见 [跑团 Harness 100 星筛选](跑团Harness_100星筛选.md)。

评估日期：2026-10-27。目标是判断哪些现有项目能用于本项目，尤其是解决“玩家提到后续剧情关键词，AI 提前揭露秘密或推进剧情”的问题。

本次下载并检查了六个仓库的固定提交快照，阅读执行循环、状态写入、剧情路由、可见性与许可证；对部分独立模块进行了本地定向测试。没有启动完整外部产品，没有调用付费模型，也没有修改本项目的游戏服务代码。

**选型结论**

没有发现可以原样接入现有 Python/FastAPI 项目、并直接保证中文 CoC 剧本约束的现成替代品。

| 项目 | 最有价值的部分 | 对本项目的采用方式 | 原样解决跳剧情 |
|---|---|---|---|
| RPG Harness | 待确认回合、程序结算、候选状态、提交与撤销 | 优先参考和移植执行结构，保留现有 CoC 骰子 | 不能；事实和地点仍可由模型提出 |
| AI TTRPG Engine | 角色可见性、合法能力集合、事件驱动状态、场景条件 | 重点参考设计；当前没有许可证，不作为直接复制代码的候选 | 状态边界较强，但实测中文叙述校验存在缺口 |
| open-tabletop-gm | 规则模块、战役文档组织、Python 工具 | 参考内容组织与规则扩展方式 | 没有看到代码强制执行剧情前置条件 |
| OpenDungeon | 内容 SDK、机制校验、状态写权限、HTTP 网关 | 若接受独立 TypeScript 服务，可进一步做验证性改造 | 不能；上下文相关性路由不等于剧情授权 |
| Chasm | Agent 工作目录、文件持久化、Git 自动保存 | 参考长会话保存；不建议作为受约束剧情引擎 | 不能；模型直接读写世界文件 |
| coc-ai-keeper-jp | CoC KP 提示、简化骰子、会话模板 | 少量内容参考，不替换现有服务 | 不能；核心仍依赖模型遵守提示 |

1. **RPG Harness：适合移植回合控制，不适合原样移植剧情权限**

仓库：<https://github.com/livingshade/rpg-harness>。

检查版本：`28dd0f93b296d7a04b046067d967a894b4f63bb5`，package.json 版本 0.16.0；MIT。

`engine.js` 与界面适配代码分离，可独立导入。执行过程包括模型提出裁定、玩家确认检定、程序结算并生成候选状态、生成叙述、提交回合；还提供撤销和保留已掷结果的恢复机制。这些结构适合替换本项目中直接由聊天推动工具调用的流程。

但 `applyEffects()` 对 `fact_add` 主要检查内容非空，对 `scene_update` 主要检查允许的字段及内容，没有剧本事实表、场景图或剧情前置条件。结构合法不代表剧情合法。

本地实验：在初始状态下，以“询问是否存在隧道”为行动，直接传入模拟模型裁定，提出新增“调查员已经知道结局”的事实并将地点改为 `locked_finale`。程序接受候选变化，提交后地点和事实都生效，拒绝列表为空。这是执行边界实验，没有使用真实模型，不代表模型每次都会产生这种裁定。

另一个实验：把提前揭露秘密的文字放进合法 XML 结果，`validateNarration()` 接受。此校验器主要保证协议和长度，不提供剧情语义证明。

还有一项默认行为不适合我们：协议把人类用户同时视为战役导演，默认接受部分 OOC 世界设定指令。应将玩家与 KP/作者权限分开，而不是照搬。

采用时应保留待确认回合、候选状态与提交机制；更换 D&D 判定为现有 CoC 骰子，并将任意事实/场景修改替换为受规则授权的行动。叙述模型仍需只接收本轮可公开内容。

证据：[执行与效果处理](https://github.com/livingshade/rpg-harness/blob/28dd0f93b296d7a04b046067d967a894b4f63bb5/engine.js#L666)、[模型协议及权限](https://github.com/livingshade/rpg-harness/blob/28dd0f93b296d7a04b046067d967a894b4f63bb5/protocol.js#L108)。

2. **AI TTRPG Engine：架构最贴近需求，但不能直接选为中文生产服务**

仓库：<https://github.com/datashaman/ai-ttrpg>。

检查版本：`0215662780d78c7def85b56be11bda336a8e2fcf`，版本 0.1.0；README 明确尚未添加许可证。

它在代码中区分玩家、GM 和未认证主体，按角色身份投影可见知识；模型只提出当前能力集合允许的行动，程序校验并记录事件。场景转换配置有 `requiredFactIds`，适合表达“取得线索之后才能进入下一剧情”。

这些是程序边界，不只是提示词；尤其值得借鉴“完整世界状态”与“模型本轮可见信息”分离的设计。

但它当前示例采用 Might/Wits/Presence、Health/Resolve 和 2d6 判定，不是 CoC。核心内容和动作仍需要作者编写，不能把现有 TXT 剧本放进去就自动获得可靠条件。

本次发现中文相关缺口：`grounded-narration.ts` 从已引用的合法结果中剥离原文，再用 `/[a-z0-9]+/g` 提取剩余词汇，检查是否属于英语修饰词白名单。纯中文追加内容不会进入这个词集合。

本地实验使用真实应用流程生成一次合法调查结果，再注入固定的模拟模型响应：

- 合法结果后追加英文“凶手是园丁”：校验拒绝，回退到确定性摘要。
- 同一合法结果后追加中文“凶手就是守墓人，最终仪式已经开始。”：校验接受，并作为模型叙述返回。

这是叙述展示层缺口，不会自动给事件库添加相应凶手事实；但玩家已经看到无依据内容，因此仍影响我们的核心目标。

该校验同时限制英文叙述必须包含原始事实句，其他英文词只能来自小型白名单。它更接近受限的文本包装，不能当成通用、自由叙述的语义验证器。

结论：最适合研究信息权限、事件状态和场景条件；需要重新设计中文叙述验证和 CoC 规则适配。当前不把仓库代码直接复制进项目。

证据：[知识可见性](https://github.com/datashaman/ai-ttrpg/blob/0215662780d78c7def85b56be11bda336a8e2fcf/src/world-knowledge.ts#L604)、[场景条件](https://github.com/datashaman/ai-ttrpg/blob/0215662780d78c7def85b56be11bda336a8e2fcf/src/locked-manor-content.ts#L459)、[叙述校验](https://github.com/datashaman/ai-ttrpg/blob/0215662780d78c7def85b56be11bda336a8e2fcf/src/grounded-narration.ts#L83)、[许可证状态](https://github.com/datashaman/ai-ttrpg/blob/0215662780d78c7def85b56be11bda336a8e2fcf/README.md#license)。

3. **open-tabletop-gm：Python 和 BRP 看起来接近，但不是现有后端的直接替代品**

仓库：<https://github.com/Bobby-Gray/open-tabletop-gm>。

检查版本：`e729519df5268e24296211a17c0f831e3055db65`；LICENSE 为 AGPLv3 或更高版本，部分规则模块另有内容许可证。

其核心是 GM 指令文档、规则模块、战役 Markdown 文件和可调用的 Python 工具。附带 BRP 百分骰规则模块及可配置的角色侧栏，可参考规则与界面配置分离的方式。

但剧本导入脚本主要提取原文；完整剧情结构由模型分析并写入战役文档。`/gm arc advance` 等推进操作在指令文档中定义，未看到等价于 `requiredFactIds` 的统一程序执行边界。不能因为有 Python 工具，就认为剧情已经由 Python 控制。

与本项目接合时，仍要另建会话调度、状态权限和剧情条件引擎。现有角色数据库和骰子服务已经覆盖其部分价值，收益主要在内容组织，而非执行内核。

证据：[剧本导入实现](https://github.com/Bobby-Gray/open-tabletop-gm/blob/e729519df5268e24296211a17c0f831e3055db65/scripts/import_campaign.py)、[战役推进指令](https://github.com/Bobby-Gray/open-tabletop-gm/blob/e729519df5268e24296211a17c0f831e3055db65/SKILL-commands.md#L162)、[许可证](https://github.com/Bobby-Gray/open-tabletop-gm/blob/e729519df5268e24296211a17c0f831e3055db65/LICENSE)。

4. **OpenDungeon：最像完整可扩展服务，但迁移成本高，剧情门禁仍需自己实现**

仓库：<https://github.com/kt3v/OpenDungeon>。

检查版本：`06509adadf285ec73045771eeb7f9947cd44832c`，版本 0.1.3；MIT。

它有独立内容 SDK、机制模块、HTTP 网关、状态存储和网页界面。机制操作可以定义 `validate()`；状态目录通过 `writableBy` 区分模型、机制与系统的写入权。这比全靠模型自律更适合做服务。

但上下文路由的 `when` 是关键词评分标签，不是布尔前置条件；`references` 对世界状态路径的匹配也是相关性信号，不能代替检查路径值是否为 true。

本地实验：世界状态中 `finale_unlocked=false`，模块配置 `triggers=['tunnel']`、`when=['finale_unlocked']` 和对应世界路径引用。玩家输入 `tunnel` 后，路由器仍选中了结局模块并返回其内容。该实验只调用路由器，无需真实模型。这不是违反它公开声明的条件语法，而是证明这些路由字段不能承担我们需要的门禁。

要采用它，需要额外实现剧情条件、可公开知识投影、受限场景移动和输出约束。整体采用还要接受 TypeScript/Node、PostgreSQL/Prisma 和另一套服务体系；保留现有 MySQL 角色库时，需通过适配器避免双重状态来源。

结论：如果计划整体转向 TypeScript，可作为底座候选；若保留当前 Python 服务，更适合移植其机制校验和状态写权限设计。

证据：[机制校验](https://github.com/kt3v/OpenDungeon/blob/06509adadf285ec73045771eeb7f9947cd44832c/packages/engine-core/src/index.ts#L346)、[上下文路由](https://github.com/kt3v/OpenDungeon/blob/06509adadf285ec73045771eeb7f9947cd44832c/packages/engine-core/src/context-router.ts#L212)、[状态写权限](https://github.com/kt3v/OpenDungeon/blob/06509adadf285ec73045771eeb7f9947cd44832c/apps/gateway/src/action-processor.ts#L152)。

5. **Chasm：适合生成式冒险和文件存档，不适合直接约束固定剧本**

仓库：<https://github.com/atisharma/chasm>。

检查版本：`0f35f79e7aaa2b77ff7a986726db7e52931ccd82`；MIT。

Chasm 把地点、人物、物品、任务和事件放在工作目录中，借助 pi Agent 读写文件，并在回合后自动 Git 保存。它证明了通用 Agent harness 可以承载持续的文字冒险。

但 Agent 同时拥有读取世界秘密和修改世界现实的能力；保存行为记录的是模型写下的内容，并不证明这些内容经过游戏规则授权。结构检查器主要验证地点坐标、双向出口、文件引用等完整性，不负责验证剧情前置条件或秘密是否允许公开。

直接采用会把我们目前“模型主导剧情”的问题迁移到文件系统。可以参考自动保存、工作区和世界资料组织；不建议用它替换当前服务的权威状态层。

证据：[回合保存扩展](https://github.com/atisharma/chasm/blob/0f35f79e7aaa2b77ff7a986726db7e52931ccd82/template/.pi/extensions/chasm-game.ts)、[结构检查器](https://github.com/atisharma/chasm/blob/0f35f79e7aaa2b77ff7a986726db7e52931ccd82/template/bin/chasm-validate)。

6. **coc-ai-keeper-jp：CoC 主题最接近，执行能力不足以替代本项目**

仓库：<https://github.com/salmonemp0w0/coc-ai-keeper-jp>。

检查版本：`9b8ed9e01d8b76cb3f363517998c47a5c60e84dd`；MIT。

包含 KP 提示、6 版默认配置、7 版概念配置、独立骰子脚本和 state.json/log.md 模板。它不提供完整剧情图、会话服务或独立的信息权限层；状态更新与秘密保留仍依赖 KP 模型执行提示。

7 版配置和奖励/惩罚骰实现明确属于简化实现，不能当成完整 CoC 7 版规则引擎。现有项目已经有更完整的网页、角色数据和服务分层，因此整体替换没有明显收益。

结论：适合参考 KP 提示和会话模板，不作为重构底座。

证据：[骰子实现](https://github.com/salmonemp0w0/coc-ai-keeper-jp/blob/9b8ed9e01d8b76cb3f363517998c47a5c60e84dd/scripts/roll.py)、[7 版配置](https://github.com/salmonemp0w0/coc-ai-keeper-jp/blob/9b8ed9e01d8b76cb3f363517998c47a5c60e84dd/prompts/profiles/7e.md)。

**本地验证范围**

| 对象 | 验证内容 | 结果 |
|---|---|---|
| RPG Harness | 引擎、协议请求、提示布局、战役四组定向测试 | 54 项通过 |
| RPG Harness | 模拟模型提出不受前置条件约束的事实和地点；协议合法但无依据的叙述 | 均被接受，显示需要额外剧情授权层 |
| AI TTRPG Engine | 知识可见性、模型行动、模型叙述、场景编排四组定向测试 | 61 项通过 |
| AI TTRPG Engine | 合法事件后追加英文/中文无依据叙述 | 英文拒绝、中文接受 |
| OpenDungeon | false 解锁标志下的关键词路由实验 | 仍返回结局模块 |
| coc-ai-keeper-jp | 骰子脚本自带测试 | 10 项通过，测试启动器临时适配 Windows Python 命令和 UTF-8 |
| open-tabletop-gm、Chasm | 执行结构和状态管理源码阅读 | 未做完整产品运行测试 |

JavaScript/TypeScript 定向测试在本机 Node 20.19.0 下运行，TypeScript 使用临时 tsx 4.20.6。AI TTRPG Engine 声明要求 Node 24+，本次结果不替代其受支持环境的完整验证。所有模型输出实验均为固定模拟响应，未测量真实模型的错误频率。

**对现有项目的建议**

保留 FastAPI、角色仓储、MySQL 和 CoC 骰子服务，优先新增一个小范围的 Python 游戏执行层：

1. 角色/会话独立的 GameState：地点、已获线索、物品、已完成事件、待确认行动、状态版本。
2. 剧情片段的可执行条件：需要哪些事实，执行哪个行动，哪些检定结果可解锁哪些内容。
3. 受限行动接口：模型提议动作，后端验证；不允许模型直接写“已知真相”或任意场景名。
4. 玩家可见信息投影：在构建模型上下文之前过滤，而不是检索到秘密后再提醒模型保密。
5. 待确认、结算、提交和事件记录：沿用 RPG Harness 的职责划分，但规则与实现适配 CoC。
6. 叙述展示边界：只提供本轮获准公开的事实；关键真相使用审核文本。自由文本校验不能冒充确定性语义证明，需覆盖中文，且检查发生在内容展示之前。

先将“查看墓地周边”改造成完整验证场景：闲聊、交涉失败、孤注一掷、发现酒瓶、合法交付、获得供述和返回主场景。用提前猜秘密、自称检定成功、假设行动和合法调查四类输入验证。通过之后，再决定是否扩大改造；不因框架名称包含 harness 就整体迁移。
