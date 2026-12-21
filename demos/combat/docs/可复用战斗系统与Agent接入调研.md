# 可复用战斗系统与Agent接入调研

核对日期：2026-12-04，Asia/Shanghai。本文比较能作为独立战斗底座的现成系统、规则库和回合框架，重点判断Agent能否在决策点参与主持。仅核对公开文档、仓库元数据和相关源码，未安装、启动或实测候选，也未改变当前项目程序、剧本或房间。

boardgame.io模块、动作执行和Agent接入位置详见[架构说明](./boardgame.io架构说明.md)，属于候选解释，不代表已经选用。

2026-12-04 CHG308补充：用户确认最终应把战斗调度能力融入现有体系，只有一套正式结算。下文的独立运行候选是此前的比较材料，不能据此另建正式权威存档；后续Demo按[验证范围](./Demo验证范围.md)评估接入成本与复用收益。

CHG309后续已实现boardgame.io Core／Flow隔离原型，见[实现与边界](./Demo实现与边界.md)及[实际验证](../results/CHG309_验证报告.md)。下文“未安装/实测”指原调研时点，不能代替本次Demo结果，也不能把隔离通过说成正式接入完成。

## 1 选型结论

优先考虑两条路线：

1. **运行Foundry与CoC7系统，通过适配层让Agent参与主持。** 原生系统已经有CoC人物、交锋卡片、骰值和伤害处理，最接近直接复用一套现成CoC系统。关键工作是验证完整交锋能否程序化、接住玩家回应，并适应浏览器运行依赖。
2. **用boardgame.io承载独立战斗流程，接入CoC规则计算。** 它提供回合、行动权限、等待其他参与者回应、状态和存储扩展；CoC规则仍需适配。适合保留自有网页，愿意建设一套专属战斗服务的方向。

本次核查的轻量CoC库没有达到可直接承接当前项目完整交锋、玩家暂停和恢复需求的程度。Evennia和Avrae具有可借鉴的文字战斗能力，但其规则或运行环境适配成本较大。

CHG304中“沿用对话段作为战斗控制中心”的草案没有被用户采纳。新的评估方向是让战斗系统维护机械流程，Agent在需要NPC决定、解释玩家行动和叙述时被调用；现有聊天和F/P成为交互与记录层。

## 2 候选对照

Stars为本次GitHub API读取值，不代表完整规则覆盖或实测质量。商业平台本体与其开源模块分别列出。

| 候选 | Stars | 类型与许可 | 可复用内容 | CoC及接入边界 |
|---|---:|---|---|---|
| [CoC7-FoundryVTT](https://github.com/Miskatonic-Investigative-Society/CoC7-FoundryVTT) | 171 | Foundry系统模块；代码GPL-3.0 | CoC人物、武器、交锋卡片、伤害和伤势等系统流程 | 依赖Foundry运行；不能当独立Python库使用；优先验证 |
| [Foundry API Bridge](https://github.com/alexivenkov/foundry-api-bridge-module) | 12 | Foundry桥接模块；MIT | MCP/REST命令入口、通用战斗控制、CoC7骰值和状态接口 | 明确存在CoC7指令，但近战对抗和原生卡片流程尚未完整开放 |
| [laurigates/foundryvtt-mcp](https://github.com/laurigates/foundryvtt-mcp) | 37 | MCP服务；MIT | Socket.IO世界数据、通用战斗读写，可选本地REST桥接 | 不是CoC专用规则接口；不能据有start_combat就宣称支持完整CoC交锋 |
| [boardgame.io](https://github.com/boardgameio/boardgame.io) | 12,507 | JavaScript回合游戏引擎；MIT | 回合/行动、回应权限、状态、日志、存储扩展和玩家视图 | 不带CoC规则；需要实现战斗Game与规则适配，值得作为独立服务底座评估 |
| [Evennia](https://github.com/evennia/evennia) | 2,125 | Python文字游戏服务器；BSD-3-Clause | turnbattle贡献模块、人物/房间、回合/装备/状态和抽象距离示例 | 战斗示例接近D&D式机制，依赖Evennia类型和Script；不是即插即用CoC引擎 |
| [Avrae](https://github.com/avrae/avrae) | 474 | Discord跑团机器人；GPL-3.0 | 文本战斗顺序、角色表、HP/状态和自动化机制 | 为D&D5e设计，Discord、数据模型和规则均需较大适配；非首选 |
| [coc_7e_combat_simulator](https://github.com/Liesegang/coc_7e_combat_simulator) | 3 | Python模拟器；LICENSE为MIT，README另有限制性说明 | 多人两阵营循环及目标/技能/回应策略插槽 | 面向批量模拟，部分规则实现有具体偏差，不作为可靠完整底座 |
| [CthulhuEngine](https://github.com/AlanQuatermain/cthulhu-engine) | 1 | Swift 6.1库；BSD-3-Clause | 人物、技能、武器和单次攻击计算 | TODO仍包括对抗、SAN、追逐等；缺少本次需要的完整战斗主持流程 |

另核对了J-Guenther/CthulhuCombatTracker（0stars，最后推送2021-05-02）和pedro-git-projects/eldritch-tools（0stars，最后推送2024-11-22）；它们不进入主推荐清单。Fantasy Grounds有官方CoC7规则集，但本轮没有核实一套可直接用于本项目的完整Agent远程交锋接口，作为次级平台选项保留。

## 3 Foundry与CoC7路线

### 3.1 原生系统能复用什么

Foundry的Combat文档维护参战者、排序、当前行动者、轮次和相关生命周期；CoC7在此基础上提供本规则系统的角色和战斗交互。[Foundry Combat API](https://foundryvtt.com/api/classes/foundry.documents.Combat.html)、[CoC7战斗说明](https://github.com/Miskatonic-Investigative-Society/CoC7-FoundryVTT/blob/develop/docs/en/combat.md)

CoC7的近战代码会关联攻击方和目标的消息、骰池及伤害消息，并能从消息保存的数据重新加载交锋。它具有可复用的交互状态，而不仅是一个掷骰函数。[近战卡片源码](https://github.com/Miskatonic-Investigative-Society/CoC7-FoundryVTT/blob/develop/coc7/apps/chat-combat-melee.js)

同时，这套代码依赖Foundry的game、Actor、ChatMessage、Foundry工具及界面。其README还同时说明代码GPL许可及平台相关素材使用边界。本路线按运行Foundry系统并桥接评估，不默认把整套代码抽出后复制到Python。[项目说明与许可](https://github.com/Miskatonic-Investigative-Society/CoC7-FoundryVTT/blob/develop/README.md#licenses)

人物和武器资料仍需要准备。CoC7 README明确仅提供部分基础示例，不包括全部官方书籍内容；安装系统不等于已经导入本模组的全部NPC、装备和规则特例。

### 3.2 现成桥接的实际能力

alexivenkov/foundry-api-bridge-module明确提供CoC7的技能/属性检定、攻击骰、伤害骰、HP、SAN、Luck、条件和人物摘要。HP伤害通过CoC7 Actor的dealDamage执行，可以利用系统已有的护甲、重伤、昏迷/濒死等处理。[CoC7伤害网关](https://github.com/alexivenkov/foundry-api-bridge-module/blob/master/src/systems/coc7/damage/infrastructure/Coc7DamageGateway.ts)

但README的Call of Cthulhu notes和实际攻击网关明确显示：

- 原生weaponCheck打开卡片；桥接没有完整接管该交锋流程，而是自行调用Foundry骰子并计算一次d100结果。
- roll-attack没有目标回应参数，不处理完整近战对抗，也不消耗弹药。
- roll-damage和apply-damage是分开的接口；后者接收damage/heal数值，不自动证明数值来自某次已获准交锋。
- 对抗/联合、战技、装填、追逐及原生卡片仍列为后续工作。

来源：[README的CoC7说明](https://github.com/alexivenkov/foundry-api-bridge-module/blob/master/README.md)、[攻击网关](https://github.com/alexivenkov/foundry-api-bridge-module/blob/master/src/systems/coc7/attacks/infrastructure/Coc7AttackGateway.ts)、[参数Schema](https://github.com/alexivenkov/foundry-api-bridge-module/blob/master/src/systems/coc7/attacks/validation/AttackRequestSchemas.ts)。

因此，现成MCP能够连接和操作Foundry，但不能把“已经有MCP攻击工具”当成“CoC整场战斗已自动执行”。需要验证能否桥接原生交锋，或补一个受约束的交锋适配层。模型不应直接获准任意写HP或跳轮；适配层仍要绑定玩家选择、实际攻击与结果。

### 3.3 版本、部署与成本

GitHub最新发布接口在本次核对返回CoC7 **9.2，2026-11-14发布**；部分搜索索引仍显示8.16，不能以搜索摘要代替当前发布状态。桥接相关源码仍注明以 **CoC7 8.16** 为依据。这是需要实际验证的版本组合差异，不能直接断言已兼容或必然不兼容。[9.2发布](https://github.com/Miskatonic-Investigative-Society/CoC7-FoundryVTT/releases/tag/9.2)

Foundry本体为商业软件，官方常规永久许可标价50美元；2026-12-04购买页显示节日折扣减10美元，税费和实际结账另算。该费用与第三方MCP托管服务不同。[官方购买页](https://foundryvtt.com/purchase/)

API Bridge模块在GM客户端浏览器内执行，通过外连WebSocket接收指令。只开Foundry服务器不保证该桥接可工作；需保持GM客户端或由独立受控浏览器维持运行。玩家可以继续使用我们现有网页，是否需要向玩家呈现Foundry页面是产品选择，不由后台桥接自动解决。

该模块默认连接foundry-mcp.com托管服务，公开REST接口也走该服务。官网把逐轮战斗追踪列在Dungeon Master订阅档，当前为10欧元/月。模块开源不等于已经获得整套可自行部署的托管后端。可另评估本地桥接或自行写薄适配层，不把托管订阅列为系统不可替代依赖。[服务与价格](https://foundry-mcp.com/)

laurigates/foundryvtt-mcp是可考察的本地替代：以Socket.IO读写世界，可选本地REST桥接；其README对lookup_rule占位、漏掉的缓存更新及start_combat可能另建遭遇有明确限制。它提供通用连接能力，仍需CoC交锋适配。[本地MCP说明](https://github.com/laurigates/foundryvtt-mcp/blob/main/README.md)

## 4 独立回合引擎路线

### 4.1 boardgame.io

这是本次候选中关注度最高的通用引擎。它管理游戏状态、回合、可用动作、玩家视图、同步和日志，允许自定义存储及不依赖React的客户端。[项目说明](https://github.com/boardgameio/boardgame.io)、[存储扩展](https://github.com/boardgameio/boardgame.io/blob/main/docs/documentation/storage.md)

最相关的机制是stages和activePlayers：在某人的回合中，可以转而只允许其他指定玩家执行回应动作，然后返回原流程。这能承载“甲发起攻击，等待乙决定闪避或反击”的控制关系；具体CoC回应规则由我们定义。[Stages文档](https://github.com/boardgameio/boardgame.io/blob/main/docs/documentation/stages.md)

它的stage/phase是局部游戏执行机制，不要求把整部剧本划为全局剧情阶段。若采用，仅用于战斗内部的行动与回应。playerView还可在服务端剔除隐藏状态，适合区分主持与调查员可见数据。[秘密状态文档](https://github.com/boardgameio/boardgame.io/blob/main/docs/documentation/secret-state.md)

需要补的内容包括CoC规则Game、人物/武器映射、玩家自然语言到行动的Agent适配、规则计算接口以及与MySQL状态的同步。其公开REST API主要面向建立/加入对局，不能假定已有任意攻击的REST端点；战斗动作可经JS客户端或我们封装的服务调用。[Server API](https://github.com/boardgameio/boardgame.io/blob/main/docs/documentation/api/Server.md)

仓库package.json仍为0.50.2；GitHub没有正式release条目不等于没有npm版本。维护者交接/参与讨论在2026年仍有更新；需评估所选提交与依赖，不以12,507stars直接推断维护质量。[package.json](https://github.com/boardgameio/boardgame.io/blob/main/package.json)、[维护讨论](https://github.com/boardgameio/boardgame.io/issues/1236)

本路线能复用成熟的回合控制框架，但不是拿来即用的CoC规则引擎。可以承接项目已有确定性规则计算；JS与Python之间怎样传可信结果及保持一次执行，需要在原型中验证。

### 4.2 Evennia

Evennia适合Python文字游戏，turnbattle示例已经分出顺序、行动、物品/条件和抽象距离，值得参考。但tb_basic直接依赖Evennia的Command、DefaultCharacter和DefaultScript；它不是独立的FastAPI战斗库，默认先攻也是随机数而非CoC的DEX顺序。[Turnbattle说明](https://www.evennia.com/docs/latest/Contribs/Contrib-Turnbattle.html)、[基础实现](https://github.com/evennia/evennia/blob/main/evennia/contrib/game_systems/turnbattle/tb_basic.py)

整合它通常需要引入文字游戏服务器基础设施，或改写对Evennia对象与Script的依赖，同时适配CoC规则。与我们已有房间、身份、MySQL和网页能力重叠较多，列为备用和参考。

### 4.3 Avrae

Avrae证明文字聊天可以承载实际回合、HP/条件及攻击自动化。其README明确围绕D&D5e、Discord和角色表自动化展开。若直接采用，要替换规则和接入层，不能仅把d20换成d100就得到CoC。[Avrae说明](https://github.com/avrae/avrae/blob/nightly/README.md)

Fantasy Grounds则有官方CoC7规则集，以及XML/Lua扩展能力；本次没有核实可复用的完整外部Agent交锋接口或独立无界面执行方式，因此不把“官方规则集存在”作为已能直接集成的结论。[官方CoC产品](https://www.fantasygrounds.com/store/product.php?id=CHAFGCOCCOC7ERS)、[平台说明](https://www.fantasygrounds.com/)

## 5 小型CoC库的源码发现

### 5.1 Python模拟器

Liesegang/coc_7e_combat_simulator已有两阵营多人循环及目标、技能、回应策略。将NPC决策替换为Agent策略，在接口形态上有可借鉴处。[README](https://github.com/Liesegang/coc_7e_combat_simulator/blob/main/readme.md)

但源码显示它主要运行整场模拟，再统计大量样本。循环没有当前项目所需的持久等待玩家回应、保存点和确认/恢复接口。还发现两处具体规则偏差：非贯穿极难伤害使用两次随机伤害相加；反击胜出会沿用一般成功等级伤害计算，可能得到极难伤害。两者与官方武器说明不符。另仅凭HP是否大于0来循环，不能当作完整伤势系统。[模拟器源码](https://github.com/Liesegang/coc_7e_combat_simulator/blob/main/coc7e_combat_simulator/combat_simulator.py)、[官方伤害说明](https://cthulhuwiki.chaosium.com/equipment/weapons.html#key)

LICENSE为MIT，但README另写个人及非商业用途说明。若考虑复制，需先厘清具体复用范围。本次只列为策略插槽和模拟思路参考，不推荐直接用作完整规则底座。

### 5.2 Swift CthulhuEngine

它是轻量人物和单次检定/攻击库，README有武器与伤害API；TODO仍列对抗、SAN、追逐、弹药及其他机制，且使用Swift。它没有替当前Python服务解决完整交锋生命周期的明显优势。[README](https://github.com/AlanQuatermain/cthulhu-engine/blob/main/README.md)、[TODO](https://github.com/AlanQuatermain/cthulhu-engine/blob/main/TODO.md)

## 6 Agent怎样嵌入独立战斗系统

以下是本项目的架构建议，不是任何候选已经实现的集成：

```mermaid
flowchart LR
    P[玩家输入或选择] --> A[战斗适配层]
    A --> E[战斗系统维护顺序规则与状态]
    E -->|需要NPC决定或解释特殊行动| G[导演Agent]
    G -->|提出具体行动| A
    E -->|实际结果或待玩家选择| N[叙述与公开信息处理]
    N --> P
    E -->|带标识的结果与快照| S[原房间的同步记录]
```

战斗系统负责机械流程；Agent在决策点选择NPC意图、解释玩家自由表达、组织叙述和合理情境裁定。普通场景和材料查询继续存在，但F/P不能作为战斗是否命中或何时扣血的唯一控制依据。

### 6.1 状态来源

战斗中的轮次、骰值和伤害只选择一个执行来源。若采用外部CoC系统，该系统承担对应字段的权威状态，我们现有MySQL保存同步投影和实际回执；不由两边分别掷骰和扣血。

进入战斗时导出当前实际位置、角色/NPC状态、装备、相关持续意图和必要规则；每个可确认的边界同步结果；退出后将HP、伤势、资源和实际场景带回普通主持。人物隐藏身份、剧本私有材料和玩家获知边界不因接入外部系统自动公开。

### 6.2 审阅的时机

现成桥接通常直接修改外部状态，不能把它接到当前“最后统一批准才生效”的流程中后假定原事务边界仍成立。需要明确：什么行动在执行前核对玩家选择和权限，哪些规则结果由引擎产生，叙述何时审阅。

可优先采用受约束的动作网关：先验证本次真实选择和可执行行动，再执行引擎动作并保存结果回执，之后生成并审阅叙述。若仍要求每个世界效果都先独立审阅，则需验证候选是否支持可靠预演/暂存；不能先扣血再指望文字退稿抹去结果。此处需要用户选定设计，尚未实施。

### 6.3 恢复与测试保存点

接入后保存点需包含外部战斗数据及ID映射，现有只备份MySQL与SQLite的流程不能直接证明能恢复外部系统。相同请求重试需要读回原执行结果，断线恢复需要确定正在等待什么选择，避免重骰或重复伤害。

开发期可先限定单场战斗和明确同步检查点，记录请求标识、外部对象ID与结果版本。所有试验使用独立数据，不替换原房、不重写SP-001，也不把研究候选当当前Harness发布。

## 7 建议的验证入口

先做与主项目隔离的Foundry/CoC7接口验证，决定是否值得接入；不先迁移当前房间或扩写全部战斗提示词。至少确认：

1. 在选定的当前CoC7/Foundry版本下，程序建立两名实际参战者、武器和DEX顺序。
2. 一次攻击能真正等待玩家闪避或反击，完成对抗和伤害，而非仅返回攻击骰。
3. 普通反击与主动极难伤害分别正确，不能由Agent随意提交伤害数值。
4. 没有人工点击GM卡片也能完成所需流程；GM客户端断开时能明确停止并恢复。
5. 重复请求、重连和进程恢复不重骰、不重复扣血，并能导出/恢复测试快照。
6. 结果可以带回现有网页和房间，隐藏资料不进入玩家视图，原有角色状态和玩家持续意图保持。

若原生系统接口和运行依赖适合，则推进Foundry路线。若更看重独立部署、可控状态和自有网页，评估boardgame.io的回应/恢复原型，并复用现有CoC规则计算。Evennia和小型CoC库不作为当前首选。

本次证据为源码/文档核对，尚不构成端到端集成通过。公开仓库元数据、部分文件SHA和查询边界保存在本机私有combat_engine_research_20261204/evidence.json；没有安装第三方系统、购买许可、运行其代码或调用游戏模型。
