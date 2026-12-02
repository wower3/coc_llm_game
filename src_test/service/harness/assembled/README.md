# assembled/ — 每个 harness 版本冻结一份“模型实际看到的输入”

一个版本一个目录，打开就是该版本的全部输入，不需要读装配代码、也不需要推演哪个片段覆盖了哪个。

```
v35/
  manifest.json          身份哈希 + 完整性哈希
  director.prompt.md     导演提示词全文
  director.context.md    导演上下文（director_context.md + knowledge_projection.md）
  director.tools.json    导演工具定义，保持顺序
  director.skills.json   技能包（模型通过 skill / read_skill_reference 工具按需读取的正文）
  review.prompt.md       审阅提示词全文
  review.fact_summary.md 审阅的另一路输入（v18+，不在 review.prompt 里）
  review.tools.json      审阅工具定义（当前为空数组）
  review.schema.json     审阅判定用的 JSON Schema（决定一条回复被接受还是退回）
  condition.prompt.md    场景条件判定（仅 v31+）
  condition.legacy.md    条件判定旧口径（仅 v31+）
  condition.path.md      条件判定路线口径（仅 v31+）
```

`director.skills.json` 单独存在的理由：技能正文**不在** `tools.json` 里。`tools.json` 只有 `skill`、`read_skill_reference` 两个工具声明，正文由运行期从内存里的技能包现取。不冻结它，快照就少一块模型实际能读到的东西（v9+ 才有，v0–v8 是空对象）。

`review.fact_summary.md` 同理：它是审阅的**第二路输入**，从不出现在 `review.prompt.md` 里。不单独冻结，快照就仍然会去磁盘读活文本。

`review.schema.json` 是第三类东西：它不是提示词，也不出现在任何 `.md` 里，但它**决定一条回复算不算合格**——审阅用它校验模型输出，同时作为 `system` 消息的结尾喂给模型（`prompt + "\nJSON Schema:\n" + schema`）。不冻结它会拿到"最新代码的 schema 配冻结的提示词"这种错配：模型按提示词写、被旧 schema 退回，三次格式重排烧完就整回合失败。2026-12-01 的 v9 真机验证就是这么挂的，见 CHG-278。

编排：`director_semantic_version` 是唯一版本号；审阅版本由它派生，条件侧 profile 又由审阅 profile 派生，所以三侧必须同目录冻结，拆开会让哈希链断掉。

## 运行期怎么读

`src_test/service/harness/prompt_source.py` 是唯一的读取入口，开关是环境变量：

```bash
HARNESS_PROMPT_SOURCE=code       # 默认：按代码装配（改造前的行为，逐字不变）
HARNESS_PROMPT_SOURCE=snapshot   # 读本目录，装配代码整段跳过
```

加载时会做三件事，任何一件不成立就拒绝启动，而不是带着可疑内容跑：

| 检查 | 不通过时 |
|---|---|
| 文件 `sha256` 与 manifest 一致（JSON 按值算，文本按字节算） | `SnapshotMismatch`，报出是哪个文件 |
| manifest 的 `version` 与请求的版本相同、`schema` 相同 | `SnapshotMismatch` |
| 请求的版本存在目录 | `SnapshotUnavailable`，报出缺哪个版本 |

三条边界，都是有意的：

1. **非默认挂载组合会被拒绝。** `mount_runtime_knowledge` / `mount_memory` / `mount_knowledge_sharing` 关掉、或 `direct_investigator_value` 打开时，运行期挂的工具和身份都会变，而快照只冻了默认组合。这时会明确要求改用 `code`，而不是拿正确的提示词配错的身份。
2. **审阅版本单独不足以定位。** 目录按导演版本编号，审阅版本由它派生，所以一个审阅版本会出现在多个目录里（v33、v34 都是 21）。通常他们一致，加载器会断言这一点；v9 是例外——它在审阅版本 6 上多开了工具契约指引，此时必须由调用方传入导演版本，否则报错而不是猜。
3. **续跑不再预建兄弟，改为按需装一次。** 以前每开一个 Runner 会顺带构造 13 个历史版本的 Runner，只为"万一有旧记录要续"。现在不建了：读到身份不同的记录时，拿四个哈希去 manifest 反查版本（`prompt_source.version_for_profile`），命中就当场装一台该版本的 Runner 继续跑；装出来的那台不再转交（`resume=False`），避免自我递归。历史版本因此仍能续，代价是每次续跑多一次装配（约 20ms），而每回合省掉 13 次。同版本中间态（`pre_*` 那批"装配中途的指纹"）在快照模式下依然空着，这类记录仍会抛 `DirectorConflict`，需要切回 `code` 续。
4. **v30 及更早已入 `prompt_hash` 的上下文，只认冻结时的那份预算。** `context` 末尾带着摘要上限的数值，执行预算翻倍会让它多一个字符，于是旧版 `prompt_hash` 再也对不上。所以：请求 v31+ 时任何预算都能跑；请求 v30 及更早时必须用 `--budget-multiplier 1`，否则拒绝（启动器默认是当前版 35 + 倍率 2，所以只有显式选旧版时才会撞上这条）。这种情况现在是直接拒绝，不再"逐个跳过兄弟"——没有兄弟可跳，也不会拿错预算去跑。
5. **`--public-room-directory` 那套挂载组合不认。** 它关掉 runtime knowledge／memory／sharing 并打开调查员价值工具（见第 1 条），属于“只冻了默认组合”的另一面。用 `--room-materials` 不带该开关即可。

开关状态由 `tests/test_prompt_source.py` 锁定：两种来源产出的提示词、工具、schema、三侧 profile 必须逐字段相同，否则测试红。

进程第一次读到冻结件时会往 stderr 打一行 `harness prompts: snapshot v<N> from …`。这是刻意留的：两种来源产出的提示词完全一样，跑出来的日志看不出区别，环境变量被服务管理器弄丢时也只有这一行能事后证明“当时读的是哪一份”。

## 两种“真”，不能混

| 东西 | 性质 | 怎么用 |
|---|---|---|
| `*.md`、`*.tools.json`、`*.skills.json` | **数据**：当时逐字喂给模型的内容 | 运行期直接读 |
| `*_sha256` | **完整性**：由上面的文件算出 | 加载时重算并比对，不一致就报错 |
| `prompt_hash` / `tools_hash` / `schema_hash` / `configuration_hash` | **身份**：当时记下的事实 | 用于比对（续跑、领取、自校验） |

身份哈希分两代，这一点必须分清（`manifest.json` 里的 `prompt_hash_tag` 就是分界线）：

| 代 | 版本 | 能否由文件重算 | 原因 |
|---|---|---|---|
| 当前代 | **v31–v35** | **能** | `prompt_hash = digest([prompt, skills, tag])`、`tools_hash = digest([tools, skills])`，`tag` 记在 manifest 里 |
| 早期 | v0–v30 | 不能 | 链式累积：v29 把上一版 `tools_hash`、条件性工具组一起算进去；v28 还会改写技能正文本身 |

所以对 v31+，“这份快照确实是那一版”是**可证明**的（`DerivedIdentityTests` 逐版重算）；对更早的版本只能靠与 `tests/prompt_baseline.json` 比对来保证“没写错”。两种保证都成立，但强度不同，别混着说。

## 现在怎么重新生成

```bash
# 全量重写（装配代码改动后）
python scripts/snapshot_prompts.py --write src_test/service/harness/assembled

# 只写某几版
python scripts/snapshot_prompts.py --write src_test/service/harness/assembled --versions 34,35

# 校验：逐版与实时装配比对，有不一致就非零退出
python scripts/snapshot_prompts.py --verify src_test/service/harness/assembled
```

重写是确定性的：同一份装配代码连跑两次，产物逐字节相同（不含时间戳、JSON 键已排序、换行固定 LF）。

## 已定版目录只读

手工改 `v35/director.prompt.md` 会让 `prompt_sha256` 对不上，`SnapshotLayoutTests` 立刻失败——这是有意的：**想改内容就开新版本，不要改旧目录。**

## 加一个新版本

因为 v31+ 的身份哈希可由文件算出，加 v36 不需要跑旧的装配代码：

```bash
cp -r assembled/v35 assembled/v36
# 改要改的文件（提示词、工具、技能）
# 给 v36 定一个新 tag，重算两个哈希，写进 manifest：
python -c "
import json,sys; sys.path.insert(0,'.')
from src_test.domain.scenario.preparation import digest
d='src_test/service/harness/assembled/v36/'; m=json.load(open(d+'manifest.json',encoding='utf-8'))
prompt=open(d+'director.prompt.md',encoding='utf-8').read()
skills=json.load(open(d+'director.skills.json',encoding='utf-8'))
tools=json.load(open(d+'director.tools.json',encoding='utf-8'))
m['version']=36; m['director']['prompt_hash_tag']='scene-director-<新后缀>'
m['director']['prompt_hash']=digest([prompt,skills,m['director']['prompt_hash_tag']])
m['director']['tools_hash']=digest([tools,skills])
json.dump(m,open(d+'manifest.json','w',encoding='utf-8',newline='\n'),ensure_ascii=False,indent=2,sort_keys=True)
"
```

`DerivedIdentityTests` 会拒绝 `prompt_hash_tag` 是空的历史版本混进来，`SnapshotLayoutTests` 会拒绝 manifest 与文件对不上。也就是说：**改完必须让测试绿**，靠记性是不行的。

还要同步一件事：把 `scripts/snapshot_prompts.py` 里的 `MAX_VERSION` 提到 36，否则测试不会遍历到新目录——这是刻意的，避免“多放一个目录但没人检查”。

等装配代码删掉之后（S3 之后），这条路就是唯一的路——这也是先冻结技能包换来的好处：早期版本那套链式哈希永远无法从文件重建，只能作为历史常量躺着。

## 已确认的结构事实（来自 `tests/prompt_baseline.json`）

| 侧 | v0–v35 里去重后 | 完全相同的版本组 |
|---|---|---|
| 导演提示词 | 31 种 | {0,1}、{15,16,17}、{22,23}、{31,32} |
| 审阅提示词 | 15 种 | {0–5}、{7–16}（除 v9）、{21–25}、{26,27}、{28,29}、{31,32}、{33,34} |
| 导演工具 | 25 种 | {0,1,2}、{3,4}、{15–19}、{33,34,35} |
| context | 1 种 | 全部 36 版相同（2471 字） |
| 叙述 | 1 种 | 不受版本影响（此事实由测试锁定） |
