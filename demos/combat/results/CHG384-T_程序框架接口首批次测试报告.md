# CHG384-T：战斗 Demo 0.11.0 程序、真实 Node 框架与隔离接口首批次测试报告

- **测试日期**：2026-12-14（Asia/Shanghai）
- **被测版本**：`demos/combat` **0.11.0**（协议 `combat-demo-0.11.0`，Cookie `combat_demo_0_11_0`）
- **运行环境**：Python 3.12.10（仓库 `venv`）、Node v22.23.4、独立临时 SQLite、本地离线武器夹具（0 MySQL 写入、0 真实模型调用、0 常驻服务变更、0 运行源码或提示词修改）
- **原始证据目录**：`demos/combat/results/local/CHG384_T/`

## 1. 分层覆盖与结果总览

| 验证层次 | 执行状态 | 结果摘要 | 证据入口 |
|---|---|---|---|
| 源码编译与导入 | 已执行 | `py_compile` 12 文件通过；10 核心模块导入通过；`node --check` `flow.cjs` / `page.mjs` 通过 | — |
| 真实 Node 框架（0.11.0 新契约） | 已执行 | `test_chg384_flow.test.cjs` **7/7 通过**；既有 `ui.test.cjs` **16/16 通过**；既有 `flow.test.cjs` **3/4 通过，1 项过时断言** | `chg384_flow_node.txt` / `ui_node.txt` |
| 程序 + 真实 Node 16 组矩阵（T01—T16） | 已执行 | `test_chg384_matrix.py` **15/15 通过**（覆盖 T01—T16 全部 16 组） | `chg384_matrix_python.txt` |
| 隔离 HTTP 接口（FastAPI TestClient） | 已执行 | `test_chg384_http.py` **2/2 通过**（`/healthz`、`combat_demo_0_11_0`、规则问答 422 拒绝、按钮取消 0 骰、幂等重放、投影边界） | `chg384_http_python.txt` |
| 既有 Python 218 项回归基线 | 已执行 | **183 通过 / 16 失败 / 19 错误**；全部 35 项均已定位为**旧测试断言/夹具过时**（详见第 3 节），未发现 0.11.0 运行代码缺陷 | `baseline_python_unittest.txt` |
| 真实模型批次 | **未执行** | 按本批授权不调用真实模型；待后续批次确认额度与连接边界后执行 | — |
| 原生浏览器/界面实测 | **未执行** | 按本批授权不操作用户界面；待后续批次执行 | — |

## 2. 16 组矩阵覆盖结论（程序与真实 Node 框架）

- **T01 装配/Schema**：行动 11 工具、问答仅 `finish_combat_reply`；`DamageAmount` 二选一、多余字段、`EffectAction` 操作字段互斥校验均按预期拦截。
- **T02 既有近战回归**：短棍主动攻击 → 闪避 → 检定确认 → 伤害确认 → 进入 `resolution` 待办（未提前推进）→ `finalize_resolution` 后原行动仅推进一次。
- **T03 战技胜负与体格差**：`weapons.build` 范围与越界拒绝通过；体格差 >= 3 在掷骰前拒绝（0 骰）；体格差 = 1 正确施加 1 颗惩罚骰；战技败于反击时只走普通反击伤害、`on_success` 不落实。
- **T04 多种成功后果组合**：单次固定伤害 + 周期燃烧效果 + 公开局面 + 缴械（`drop_weapon`）声明时 0 副作用，对抗胜出后一次全部落实，目标改用 `unarmed_1`，仅消耗一次主动行动。
- **T05 取消按钮**：玩家主动战技 0 骰撤回不落后果；对 NPC 攻击的闪避撤回保留原 NPC 攻击声明；命中后伤害确认 `modifiable=False` 且 `modify` 明确拒绝。
- **T06 通用伤害**：固定 0 / 固定正值均 0 骰；玩家随机伤害需确认；无骰公式或负下限公式在执行前拒绝。
- **T07 伤势后续**：重伤触发 `constitution` 确认，失败后进入 `unconscious`，但程序不自动改写 `can_participate`，由导演显式提交。
- **T08 & T09 周期效果边界/修改/结束**：新增不立即扣血；真实轮末仅触发一次并递减 `remaining`；同期限修改描述与伤害不重置剩余次数；换目标拒绝；耗尽自动结束且重复结束被拒。
- **T10 参战调度**：全员 `can_participate=False` 进入 `waiting=True` 且不自动 `gameover`；恢复后清除 `waiting` 并正常接续。
- **T11 & T12 复核顺序与明确结束**：`resolution` 复核 + `end_combat=True` 正常收尾；存在未完交锋/强制后续时 `end_combat` 被明确拒绝。
- **T13 问答只读**：问答仅挂载 `finish_combat_reply`，尝试 `end_combat=True` 被 `read_only_question` 拒绝，前后机械状态与流程完全一致。
- **T14 事务与接续幂等**：工具执行后注入网络异常触发暂停；同 `command_id` 精确重放不重复调用模型；`continue` 接续后不重复执行已落盘操作且 0 额外掷骰。
- **T15 投影边界**：公开视图包含 `can_participate`，隐藏 NPC `hp` / `skills`。
- **T16 六人完整轮（规则演练）**：`squad` 6 人建局与自动 NPC 推进至玩家决策点正常完成。

## 3. 既有测试 36 项失败/错误分类（均为旧测试假设过时）

本批未修改任何旧测试文件、运行代码或提示词，原始失败完整保留在 `baseline_python_unittest.txt` 中：

1. **测试辅助解析器过时（导致 19 项 ERROR + 多项 paused FAIL）**：`tests/text_input.py` 第 42—46 行正则未适配 0.11.0 人物概况新增的 `参战/暂不参战` 列，导致 `statuses['参战']` 抛出 `KeyError: '参战'`；凡使用 `NativeModel`（内部调用 `read_context`）的旧测试均在第 1 次模型调用即触发异常并暂停。
2. **工具数量与名称断言过时（3 项 FAIL）**：`test_combat_demo.py`、`test_native_tools.py`、`test_tactics.py` 仍断言 7 工具列表，而 0.11.0 已扩展为 11 工具。
3. **自动结束与立即推进断言过时（3 项）**：`flow.test.cjs` 第 39 行仍期待 `settle({ending:'pc'})` 自动 `gameover='pc'`（0.11.0 改为 `synchronize({end:true})` 明确结束）；`test_tactics.py` 2 项仍期待检定后立即返回原 `actor_ref` 而非进入 `resolution`。
4. **提示词与固定文案断言过时（2 项 FAIL）**：`test_questions.py` 仍检查已按 CHG383 精简删除的旧提示词片段 `'不代NPC作新选择'`；`test_result_scope.py` 仍检查旧伤害等待文案 `'命中结果已确定，请确认伤害骰。'`（现为 `'伤害来源已确定，请确认本次伤害骰。'`）。

**修复建议（针对后续测试维护）**：待用户确认后，可统一更新 `tests/text_input.py` 支持 `参战` 列，并按 0.11.0 新契约同步上述过时旧测试断言；无需修改 0.11.0 运行代码。

## 4. 保护边界声明

- 未修改任何 0.11.0 运行源码、提示词或旧测试文件；新增 3 个独立测试文件：`test_chg384_flow.test.cjs`、`test_chg384_matrix.py`、`test_chg384_http.py`。
- 未调用真实模型，未操作常驻服务（15832/15830/15800/15799）、用户 Cookie、用户局、MySQL 或固定保存点；未执行 `git reset`/`clean`/提交推送。
