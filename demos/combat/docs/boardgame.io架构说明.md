# boardgame.io架构说明

CHG-314当前0.2.0已接入Core/Flow，新增骰前revise动作，允许修改未执行方案并保留已声明NPC攻击。当前单导演/两原生工具、逐项确认、实际骰点及保存均由Python协调，见[当前实现](./Demo实现与边界.md)。下文CHG309旧原型细节保留为历史，不能恢复独立审阅或旧限额。

本文展示boardgame.io联网模式的原生架构，以及将Agent接在外层的可选设计。源码核对基于2026-12-04读取的main提交`47adef2b46e375999931209ba7b41e9654c506e1`，不代表已在本项目安装或接入。

CHG309后续：已在独立Demo实际安装npm 0.50.2，复用Core／Flow纯转换；未启动完整Master／Storage／广播，也未接入正式房间。实际实现、与本文main版本的区别及统一提交边界见[Demo实现与边界](./Demo实现与边界.md)。

boardgame.io提供通用的回合游戏执行框架。开发者定义Game描述游戏状态如何变化，框架处理动作入口、流程、服务器权威状态、同步及存储接口。CoC规则、人物数据和主持Agent仍需自行接入。

## 1 联网模式结构

```mermaid
flowchart TB
    UI[玩家网页] --> C[Client 客户端]
    C -->|动作 身份 状态版本| T[Socket.IO传输与对局队列]
    T --> M[Master 服务器协调器]
    M --> R[Core 状态处理器]
    R --> G[Game 开发者定义的游戏规则]
    R --> F[Flow 回合 阶段与行动权限]
    R --> P[Plugins 骰子 日志与事件扩展]
    R -->|新状态| M
    M <-->|读取与保存| DB[(Storage 存储适配器)]
    M --> V[playerView及日志过滤]
    V -->|各玩家可见的状态| C
    C --> UI
    L[Lobby 建立及加入对局] --> DB
```

图中规则、流程及插件是同一状态处理链的协作模块，不是三个独立服务。Master是服务器协调器的类名。Lobby提供对局管理；普通动作由客户端和游戏传输提交，不能把Lobby REST接口当作完整战斗接口。

| 模块 | 责任 | 主要源码 |
|---|---|---|
| Client | 建立动作调用入口、订阅状态、在允许时做本地预演 | src/client/client.ts |
| Server与Transport | Koa服务、默认Socket.IO、按对局组织连接/队列和消息 | src/server、src/server/transport/socketio.ts |
| Master | 配置认证后核验身份，核对活跃玩家、可用操作及默认状态版本，协调执行/存储/发送 | src/master/master.ts |
| Core / Reducer | 对动作计算新状态，处理非法动作、流程和插件、更新状态编号 | src/core/reducer.ts |
| Game | setup、moves、回合配置、结束条件及玩家视图等游戏定义 | docs/documentation/api/Game.md、src/core/game.ts |
| Flow | 当前行动者、回合与阶段切换、钩子和可用动作 | src/core/flow.ts |
| Plugins | 随机、日志、事件及自定义扩展；包含插件状态和玩家过滤 | src/plugins、docs/documentation/plugins.md |
| Storage | 保存/读取对局状态、日志及元数据；可自定义后端 | src/server/db、docs/documentation/storage.md |

来源：[Master](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/master/master.ts)、[Reducer](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/core/reducer.ts)、[默认传输](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/server/transport/socketio.ts)。

## 2 Game由我们定义什么

Game是游戏定义对象，不是剧情文本或主持模型。主要组成如下：

| 配置 | 作用 | CoC适配示例 |
|---|---|---|
| setup | 创建初始G | 参战者、实际装备、HP及待处理状态 |
| moves | 修改游戏数据的合法操作 | 声明攻击、选择回应、应用可信交锋结果；这些名称和逻辑需要我们实现 |
| turn.order | 定义行动顺序 | 结合DEX及适用规则组织行动机会 |
| turn.stages | 同一行动期间允许哪些人作哪些操作 | 攻击后暂时只允许目标回应 |
| turn.endIf / onEnd | 判断和处理行动机会结束 | 处理已消耗机会和适用的后续 |
| phases | 可选的局部游戏配置切换 | 可不用；不要求给整个剧本恢复全局剧情阶段 |
| endIf / onEnd | 判断和处理本场对局结束 | 实际脱离、失能或其他已成立结束条件 |
| playerView | 决定每个玩家收到什么G | 隐去对手私有数值和身份等 |

框架判断某个move此时是否开放，具体HP、命中、反击、伤势和武器合法性由Game或适配的规则计算实现。Moves按状态计算，官方要求不依赖外部状态或产生状态修改之外的副作用；不应把等待大模型或任意HTTP请求直接放进move。

来源：[Game接口](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/docs/documentation/api/Game.md)、[状态与动作概念](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/docs/documentation/concepts.md)、[MoveFn类型](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/types.ts)。

## 3 状态怎样保存

| 字段 | 谁维护 | 含义 |
|---|---|---|
| G | 游戏定义及合法moves | JSON可序列化的实际游戏数据；CoC参战者、HP、待回应攻击和整轮计数可以放在这里 |
| ctx | 框架流程 | currentPlayer、playOrder、activePlayers、turn、phase、gameover等 |
| plugins | 框架/扩展 | 随机状态和其他插件数据 |
| _stateID | 框架 | 动作同步的状态编号，默认用于拒绝基于过时状态的请求 |
| deltalog及撤销相关数据 | 框架 | 当前增量日志与适用的撤销/重做状态；不能直接等同完整审计保存点 |

ctx.turn通常对应框架中的一个玩家行动期，不能直接当作CoC中所有参与者都行动过的一整轮。playerID表示框架玩家/控制者，也不天然等于每一个NPC实体ID；多NPC和多人控制关系需要映射。

_stateID是对局状态版本，与项目房间state_version需要建立映射，也与Harness发布版本无关。

默认Server未提供db时使用内存存储；真正持久化需要配置适配器。现有项目的MySQL不会自动接通，可按StorageAPI实现自己的存储，或选择单独存储再做同步。[类型定义](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/types.ts)、[Server接口](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/docs/documentation/api/Server.md)、[存储扩展](https://github.com/boardgameio/boardgame.io/blob/main/docs/documentation/storage.md)

## 4 一次动作怎样流转

1. 客户端通过client.moves里的已登记操作提交动作，带控制者身份和当前状态编号。
2. 默认Socket.IO传输组织对应对局的请求；Master读取元数据/状态，按配置核验凭据。
3. Master核对当前是否仍在游戏中、谁能行动、此时是否开放该动作，以及默认状态编号是否一致。
4. Reducer调用Game中的move，处理流程钩子和插件；非法动作可被拒绝，合法动作形成新状态及新_stateID。
5. Master安排同步和存储；发送前调用玩家视图、插件视图及日志过滤，各玩家收到其对应状态。

客户端可以对部分操作先预演，服务器结果仍是联网模式的权威。私有规则和可信骰等可以采用仅服务端动作，避免依赖浏览器预演值。[Reducer](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/core/reducer.ts)、[客户端动作入口](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/client/client.ts)

当前Master.onUpdate的实际顺序是先发送更新/补丁，再写存储及元数据；图中把二者画成协调器的两条职责，没有宣称先持久化成功才广播。因此，接入时仍需验证本项目需要的可靠提交、回执和故障恢复边界；不能以界面已更新推断所有数据已可靠落库。

## 5 攻击后等待回应怎样表达

以下为CoC Game的拟定动作，不是boardgame.io自带的CoC操作：

```mermaid
flowchart LR
    A[攻击者提交声明] --> B[G保存待回应攻击]
    B --> C[activePlayers切到目标的回应stage]
    C --> D[目标选择闪避反击或其他适用行动]
    D --> E[执行我们定义的CoC交锋逻辑]
    E --> F[更新G并按规则继续流程]
```

Stage允许在一名玩家的行动期中，暂时只开放其他指定玩家的回应动作。currentPlayer可以仍是发起者，实际允许回应的人由activePlayers决定；框架据此限制动作。Stage名字、具体动作、退出条件和规则处理需要Game定义。[Stages文档](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/docs/documentation/stages.md)

它能帮助实现“收到声明后可靠等待另一方作选择”，无需让模型仅靠记忆维护这个先后关系。CoC近战平手、反击伤害、围攻、多攻击及HP后续等仍需我们实现或适配。

## 6 私有信息与扩展

playerView过滤G，插件也能定义自己的玩家视图，日志可按动作配置隐藏参数。框架提供通道，哪些内容属于调查员已知仍需由我们的规则与知识投影决定。ctx通常作为框架元数据随状态发送，不应把隐藏身份/私有数值随意塞进ctx。[视图过滤源码](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/master/filter-player-view.ts)

插件可在动作周围包装行为、保存扩展数据、拒绝非法动作或限制客户端执行。已有random/log/events等能力可以复用；项目现有骰子服务与框架随机插件只能选择清楚的执行来源，不能两边各掷一次。[插件接口](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/docs/documentation/plugins.md)

src/ai内有RandomBot、MCTSBot等游戏机器人实现。这不是已经具备CoC语义主持能力的大模型Agent；语言理解、NPC目的和叙述接入是我们自己的扩展。

## 7 Agent接在哪里

建议放在规则执行核心之外：读取当前可见状态和待决策事项，解释玩家输入或决定NPC行动，形成有结构的动作，再交给boardgame.io进行合法性与状态处理。规则move同步改变状态，不在中间等待大模型返回。

| boardgame.io承担 | 我们需要提供 |
|---|---|
| 动作和状态处理、活跃玩家、stage/turn流程 | CoC Game及适用规则、NPC与控制者映射 |
| 默认连接/同步、存储接口、玩家视图接口 | 现有网页/房间适配、MySQL与保存点接线、实际知识边界 |
| 通用日志和随机扩展能力 | 实际骰来源、独立审阅位置、可靠回执和故障恢复 |
| 可调用的moves和状态查询 | Agent理解自然语言、NPC决策及玩家正文 |

当前项目使用Python，而boardgame.io核心使用JavaScript/TypeScript。可以封装为独立Node战斗服务，但语言间调用、可信结果和状态边界需要设计；不能把已有Python规则函数当成可直接在move中异步调用的函数。此为候选架构说明，尚未选型或实施。

## 8 与现有权限、状态和审阅是否冲突（CHG307）

2026-12-04追加源码对照。结论：两层检查可以共存，但原样并行运行两套完整入口、存档和发布机制并不能直接兼容。保留现有权限为业务入口，Master只承接战斗流程是候选边界，尚未实现或验证。

| 校验 | 本项目当前实现 | Master原生职责及接入边界 |
|---|---|---|
| 登录身份 | AuthService.authenticate核对登录会话、有效期与账号启用状态 | Master在配置auth时认证对局credentials；不是自动识别本项目登录令牌。需要受控身份适配，单纯传入user_id不等于认证 |
| 房间与角色 | SessionService.require_member核对有效成员/房主，require_actor核对调查员控制者；业务写入沿用同一工作单元的房间锁 | Master的match/player与活跃玩家检查不能替代本项目成员资格、房主能力和调查员控制权。对局/控制者映射由服务建立，不能信任客户端自行指定 |
| 当前允许行动 | TurnService拒绝新结案命令、房间活跃回合等 | Master根据gameover、activePlayers与允许的move限制战斗动作。两者要分清整局结束与一次战斗结束，及普通输入与战斗回应 |
| 状态版本 | TurnService.submit检查expected_state_version，RoomStateService在写入入口再次检查 | Master检查_stateID。两者版本范围不同，不应直接等同；一个调查回合可含多次战斗动作，适配协议需绑定双方实际状态及行动编号 |
| 重复与提交 | 相同command_id及请求摘要返回原回合；SettlementService审阅后重新核对输入，在事务内写数值、回执及完成状态 | Master的版本检查不是现有命令幂等回执；原生更新/广播顺序也不等于本项目批准后事务提交，必须设计桥接 |

本项目依据：[认证](../../../src_test/service/auth_service.py)、[成员与角色控制](../../../src_test/service/session_service.py)、[回合准入](../../../src_test/service/turn_service.py)、[状态写入口](../../../src_test/service/room_state_service.py)、[批准结算](../../../src_test/service/settlement_service.py)。Master依据为本文绑定提交的[onUpdate源码](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/master/master.ts)。

需要验证的实质冲突：

1. 若Master与现有结算服务各自扣HP/弹药，同一攻击会执行两遍，或两个存档产生不同结果。应先选定战斗状态的唯一写入口与最终提交协议，而不是两边独立推进后互相覆盖。
2. 若Master已更新并广播伤害，现有审阅随后退回，玩家会看到未获批准的事实。需要决定何时审查行动语义、何时固定实际骰值、何时批准叙述和正式发布；不能把原生Master说成已有预演/批准提交能力。断线接续保留已发生的骰点，语义退回不能自动重掷。
3. 若普通回合一直挂起等待闪避，TurnService的RoomBusy会挡住下一条普通命令。回应应有明确的持久化决策点及受控入口，或在交互段完成后等待下一段；不能简单取消活跃回合锁。
4. 一个控制者可能管理多个NPC；activePlayers限制控制者的动作权限，不独自证明该具体NPC尚有行动/反应机会。Game仍需核对参与者与控制权。
5. 现有保存点只覆盖现有数据。新增Node运行状态必须纳入同一逻辑保存/恢复边界；外部StorageAdapter不自动使两套存储具备原子提交。

目前建议保留现有账号/房间/角色授权、已结案限制、幂等回执及最终批准发布，把框架的战斗调度作为独立原型评估。若选完整Master，以上桥接是必须完成的集成工作；若桥接成本超过复用收益，可以只参照其流程设计或评估较小范围的核心复用。两条路线尚未决定，本节没有改变当前架构或授权接入。

## 9 原生AI/Bot怎样使用（CHG312）

2026-12-04核对已安装npm0.50.2源码与本文绑定的main提交。框架可完全不用AI；原生提供可选的游戏机器人Bot，不包含默认的大模型主持、规则解释或独立审阅流程。CHG310最终保留哪些Agent仍在讨论，不能据本节直接启用或删除角色。

| 原生组件 | 职责 | 依据 |
|---|---|---|
| Bot | 可扩展的动作选择接口，play(state,playerID)异步返回action及可选metadata | [bot.ts](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/ai/bot.ts) |
| RandomBot | 从开发者枚举的候选动作里随机选择 | [random-bot.ts](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/ai/random-bot.ts) |
| MCTSBot | 使用规则Reducer模拟后续并进行蒙特卡洛树搜索；支持搜索深度/次数及目标评估输入，效果依赖游戏建模 | [mcts-bot.ts](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/ai/mcts-bot.ts) |
| Step / Simulate | 分别调用Bot执行一步，或推进模拟至结束/深度限制 | [ai.ts](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/ai/ai.ts) |

开发者通过Game.ai.enumerate(G,ctx,playerID)提供候选动作，Bot返回move及参数或游戏事件；Bot本身不决定规则。枚举函数也是开发者代码，不应视为代替服务端校验的权限边界。假设我们定义了攻击/闪避等动作，Bot可以在这些动作间选择，但这些CoC动作并非框架内置。

典型执行链：当前状态与轮到的玩家/活跃回应者 → Bot.play选择动作 → 框架入口/Reducer核对并执行Game规则 → 更新状态。原生流程不要求再由另一个模型阅读并批准。没有审阅模型不等于没有程序规则检查。

[Local传输源码](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/client/transport/local.ts)支持配置bots的玩家ID映射：状态变化后检查是否有机器人可行动，调用相应play，再送回LocalMaster.onUpdate。这是本地模式已有接线，不代表任意联网服务器配置后都自动具备同一Bot托管或LLM服务。Step也提供显式逐步驱动，Simulate用于模拟。

Bot.play返回Promise，因此技术上可以在自定义Bot或外部决策适配层等待大模型，输出结构化动作交程序执行；这与在同步move里等待网络请求不同。需要另行实现自然语言、角色目标、情境修正和叙述，原生RandomBot/MCTSBot不能理解厨房的锅或玩家的开放行动。MCTS也需可模拟的完整规则/结果模型，不能直接把当前Python远程掷骰带入搜索，造成模拟时执行真实检定。

本地Bot接收的state不应被误当成已经按NPC知识过滤；若接LLM须按角色/任务另定输入范围。我们的战斗草稿目前只用Core/Flow，NPC决策由Python侧模型调用完成，并没有接原生RandomBot或MCTSBot；本次核对未运行Bot、调用模型或改变Demo。

对设计的启示：可用“LLM理解/选择动作＋程序执行规则”构成基础方案；独立审阅是针对本项目开放语义主持的可选增强，不是boardgame.io强制要求。是否采用仍应通过CHG310讨论及同组案例比较确定。

## 10 对本项目真实可复用的内容（CHG313）

2026-12-04对照[实际flow.cjs](../src/flow.cjs)、Python调用边界、已安装npm0.50.2及本文绑定main源码。结论：当前实际复用是通用动作/状态与阶段权限框架，不是现成CoC战斗规则或完整多人战斗调度器。工具字段、Game动作和CoC规则适配均由本项目定义。

| 原生机制 | 当前实际复用 | 我们仍负责 |
|---|---|---|
| InitializeGame | 初始化框架G/ctx、玩家顺序容器及插件状态 | 参与者数据、初始HP、装备与开场 |
| CreateGameReducer | 将当前状态和结构化动作送入框架处理管线，得到下一状态 | 每个move实际做什么、哪些业务前提成立 |
| stage与activePlayers | respond/resolve期间限定可行动的席位及允许move，响应可发生在发起者的行动期内 | stage名称、切换条件、谁该回应、回应方式和NPC/玩家控制者映射 |
| 流程事件 | setActivePlayers、endTurn、endGame执行对应框架状态变化和生命周期 | 何时调用、下一角色是谁、为何结束，以及救助后续是否仍需要处理 |
| 通用非法动作机制 | 框架拒绝当前stage不可用move/非活跃玩家；INVALID_MOVE拒绝Game回调判定的非法动作 | 距离、武器持有、阵营、具体CoC机会等合法性定义；这不是现有账号权限 |
| 状态结构与编号 | G/ctx和_stateID随流程往返，便于携带流程快照 | SQLite/正式数据库、并发与请求幂等、骰点证据、恢复和发布；_stateID不替代这些 |

依据：[Stages](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/docs/documentation/stages.md)、[Reducer](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/src/core/reducer.ts)、[Game配置](https://github.com/boardgameio/boardgame.io/blob/47adef2b46e375999931209ba7b41e9654c506e1/docs/documentation/api/Game.md)。

实际示例中，declare/respond/settle/pass、G.pending、按DEX排序、G.round递增、disabled列表和跳过失能者的advance循环均为我们编写；框架负责执行已配置的move权限、事件和状态管线。不能把“有turn.order扩展点”说成“已实现CoC DEX与所有行动/反应规则”。

### 10.1 可以接入但当前没有使用

| 原生能力 | 当前边界 |
|---|---|
| Client/Server、Master、Socket.IO同步 | 存在，但当前选择Python单入口、内部Node计算，不启动原生联网服务；不能计作现阶段已获得的联网收益 |
| playerView及日志隐藏 | 可过滤框架状态，但当前网页/规则数据由Python管理，未接入；仍需实际受众与NPC知识边界设计 |
| Storage接口 | 可自定义存储，但不自动适配现有MySQL事务、回执和保存点；当前未使用 |
| random/log/events等插件 | 框架有扩展机制，当前CoC骰点由Python产生/保存；不能两边各掷一次或把普通框架日志当规则证据账本 |
| RandomBot/MCTSBot、Step/Simulate | 可用于自动动作/模拟，但当前未接Bot；MCTS还需要能在模拟中执行的CoC规则模型，不能直接触发真实骰点或远程结算 |
| undo/redo | 原生功能不等于本项目带骰点/累计调用/发布的恢复协议，未采用 |

上述原生模块此前核对见第1—9节。本节没有重新安装或运行这些功能，也没有通过写文档将未用能力变成已实施。

### 10.2 无法直接复用成品的部分

CoC命中/闪避/反击、围攻/战技、武器/DB/极难伤害、射击/掩体、伤势/急救/脱离等规则；自然语言理解、情境裁定、NPC动机与叙述；Demo独立工具schema/注册/执行；玩家确认、幂等与保存恢复，均需我们实现或适配既有通用组件。boardgame.io不提供这些CoC成品。

### 10.3 复用收益尚未证明优于其他实现

当前框架帮忙省去的是通用动作处理管线、阶段行动权限和事件流转的一部分基础工作，CoC与主持的大部分特有工作仍在。若坚持Python主持/规则/存档并只取Core/Flow，复用范围相对窄，同时增加Node调用、序列化和internal入口版本依赖的成本。框架并非必需组件，不能在没有对照验证时宣称它显著减少工作量或性能更好。

本次只澄清事实与适用边界，没有擅自更换底座、删除Node或重新施工。CHG310已定的导演＋规则程序、独立工具及调用配置保持，最终框架取舍仍依据用户讨论和验证结果。

### 10.4 为什么选择性接入，而不是使用全部模块（LOG-756）

用户澄清其没有引入/移除框架的倾向，只想知道我们引入了什么、其他为何不用。以下是当前草稿的工程判断，不把提问解释为换底座授权。

首先区分两类“我们写的”：CoC Game、动作语义和Agent工具是框架要求应用定义的业务内容，原生没有现成CoC版本可直接启用；联网、存储、随机和机器人等则是原生已有能力，我们在当前结构中选择了其他接线或暂不使用。

| 原生模块 | 当前选择与原因 | 是否必须永远不用 |
|---|---|---|
| Core/Flow、stage/activePlayers、事件 | 已用；适合表达行动期间切给对方回应、允许动作和后续切换，集中复用流程框架 | 当前保留，仍需测试适配是否可靠 |
| Master/Server/Lobby/Socket.IO | 当前由Python提供入口和权威业务状态；启用整套需重定对局/身份/存储/发布边界。先验证战斗而不扩大成整套服务改造 | 可以接，但需要明确适配；不是单端口天然不能用它 |
| Client | 原生Client配合框架动作/状态传输；当前网页使用Python API，直接并列会多出一套前端状态接线 | 若以后采用其同步通道可启用；不要求网页必须React |
| Storage | 能保存框架状态，但确认、实际骰点、调用累计、回执等还需本项目存储契约。当前统一在Demo SQLite，未来适配正式提交 | 可以编适配器，不自动获得跨业务事务和保存点能力 |
| random | 有种子随机能力；当前CoC计算与骰点证据在Python，选同一侧方便确认/恢复绑定。没有自写随机数发生器，而是使用Python随机源与既有规则原语 | 可以改用，但必须只有一个实际骰点来源并适配证据 |
| playerView | 原生可过滤G；当前包含HP等的输出从Python API生成，因此过滤也集中在Python | 若状态/同步归属变化，可采用或补接，不能默认NPC信息已过滤 |
| RandomBot/MCTSBot | 当前已选导演LLM，需要自然语言、NPC目标和情境解释；原生Bot不现成提供这些。MCTS还需可模拟规则模型 | 可用作测试基线/建议器，不因原生存在就自动接入 |
| log/undo/redo | 框架日志及状态撤销不包含本项目全部调用、骰点、确认和已展示内容的恢复语义；当前不拿它替代真实回执/恢复 | 能适配局部用途，但不能直接当现有游戏回滚协议 |

InitializeGame/Core会运行所需的默认插件；“未接入random/log业务用途”不表示核心里完全没有这些插件。这里统计的是我们显式采用的业务能力，而非安装包是否包含文件。

不使用某模块也不等于从零重写等价基础设施：HTTP由FastAPI承担、持久化使用数据库、随机源来自Python、模型传输有现有适配器；Demo工具按用户要求独立。CoC业务规则仍必须定义，这部分不是为了绕开boardgame.io的已有CoC实现。

当前判断是先用Core/Flow验证战斗流程、由Python集中主持与规则/存储/确认链，控制原型接入范围。收益是职责集中、无需同时重做整套对局服务，代价是跨语言桥接和部分现有校验重叠。这个判断不构成性能或工作量对照结论，也不要求用户先偏向保留或移除框架；本次没有更换底座或修改运行方式。
