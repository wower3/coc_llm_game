# CHG384-T：第二批程序测试、既有全量回归与真实缺陷报告

- **测试日期**：2026-12-14（Asia/Shanghai）
- **被测版本**：`demos/combat` **0.11.0**（协议 `combat-demo-0.11.0`，未修改任何运行源码或提示词）
- **运行环境**：Python 3.12.10（仓库 `venv`）、Node v22.23.4、真实 Node `boardgame.io`、独立临时 SQLite、本地离线武器夹具（0 真实模型调用、0 界面操作、0 常驻服务变更）
- **原始证据目录**：`demos/combat/results/local/CHG384_T/`（保留首批次原始失败记录 `baseline_python_unittest.txt` 及本批 `batch2_*.txt`）

## 1. 全量回归与新增矩阵结果总览

| 测试套 | 执行状态 | 结果 | 说明 |
|---|---|---|---|
| 既有 Python 全量（13 模块，218 项） | 已执行 | **218/218 通过** | 修复 `tests/text_input.py`、`NativeModel` 及过时断言后全部通过；原 35 项失败均确认为旧夹具/过时断言 |
| 既有 Node `flow.test.cjs` | 已执行 | **4/4 通过** | 更新第 3 项为 0.11.0 明确结束契约后通过 |
| 既有 Node `ui.test.cjs` | 已执行 | **16/16 通过** | 保持全过 |
| 新增 Node `test_chg384_flow.test.cjs` | 已执行 | **7/7 通过** | 真实 boardgame.io 新契约专项 |
| 强化 16 组矩阵 `test_chg384_matrix.py` | 已执行 | **15/16 通过，1 项真实缺陷 ERROR** | 1 项为 `test_T04b_disarm_success_vs_fight_back_full_combat_context` 复现的 `DEF-CHG384-01` |
| 隔离 HTTP `test_chg384_http.py` | 已执行 | **2/2 通过** | `/healthz`、独立 Cookie、按钮取消、幂等重放、隐私边界 |
| 真实模型批次 / 原生界面批次 | **未执行** | 未执行 | 本批未授权，待后续批次 |

## 2. 发现的真实运行程序缺陷（本批未修改运行代码）

### DEF-CHG384-01：战技缴械成功且目标选择反击时，`model_exchange` 抛出 `KeyError` 崩溃

- **自动化复现用例**：`demos/combat/tests/test_chg384_matrix.py::CHG384MatrixTests::test_T04b_disarm_success_vs_fight_back_full_combat_context`
- **复现步骤**：
  1. 玩家在 `model` 模式下对敌方（持有 `weapon_1`）声明战技 `declare_combat_maneuver`，`on_success` 包含 `drop_weapon`（缴械目标的 `weapon_1`）。
  2. 敌方选择 `respond_to_attack(response="fight_back", weapon_name=...)`，`state["exchange"]["defense_weapon"]` 记录为 `"weapon_1"`。
  3. 玩家确认对抗检定并胜出，`drop_weapon` 立即将 `state["weapons"]["weapon_1"]["holder"]` 置为 `None`，并将敌方 `weapon_ref` 改为 `"unarmed_1"`；随后进入 `resolution` 待办（`state["exchange"]` 仍保留用于复核）。
  4. `Combat.submit()` 紧接着为导演构造上下文：`runtime.py:300` → `self._work()` → `self.context()` → `context_view.model_exchange(state, catalogue)`。
- **预期结果**：导演正常收到含原交锋武器名称的上下文并进入 `resolution` 复核。
- **实际结果**：抛出未捕获异常 `KeyError: 'weapon_1'`，导致本次 `confirm` 请求崩溃。
- **根因与代码位置**：`demos/combat/src/context_view.py:114-115`
  ```python
  for field,who in (('attack_weapon',ex['attacker']),('defense_weapon',ex['defender'])):
      if ex.get(field):out[field+'_name']=names.item_labels(state,catalogue,who)[ex[field]]
  ```
  `names.item_labels(state, catalogue, who)` 仅返回 `who` **当前持有**的装备字典。`weapon_1` 已被缴械掉落（`holder=None`），不再属于 `who` 的当前持有清单，直接下标查找触发 `KeyError`。
- **影响**：任何带 `drop_weapon` 的战技在目标选择 `fight_back` 并由攻击者胜出后，只要进入导演上下文渲染（`resolution`、后续伤害确认或期间提问）即必现崩溃。
- **修复建议**：在 `model_exchange` 中先查 `names.item_labels(state, catalogue, who).get(ref)`；若缺失，回退从 `state["weapons"].get(ref) or state["objects"].get(ref)` 调用 `names.item_name(item, catalogue)`（与同文件 `model_result` 第 94—95 行保持一致）。

## 3. 原 36 项既有测试失败根因归类（已 100% 闭环验证）

1. **`tests/text_input.py` 解析器过时（波及 23 项）**：未解析 0.11.0 新增的 `参战/暂不参战` 列及 `未记录失能伤势` 状态文案。修复解析器后 23 项直接恢复通过。
2. **模拟导演 `NativeModel` 未适配 `resolution` 待办（波及 3 项）**：遇到 `decision["kind"] == "resolution"` 时 `actor_ref` 为 `None`，旧模拟导演试图查 `actors[None]`。适配 `resolution` 后全部通过（且 `test_cached_npc_reply_and_dice_survive_failed_commit_and_new_segment` 的调用数由 2 增至 3，符合新增 1 次复核的设计预期）。
3. **过时契约断言（10 项）**：7→11 工具列表（3 项）、`flow.test.cjs` 自动结束→明确结束（1 项）、`test_tactics.py` 检定后先进入 `resolution`（2 项）、`test_weapons.py` 固定伤害标签与 `finish` 返回 `continue`（2 项）、`test_questions.py` / `test_result_scope.py` 文案更新（2 项）。全部更新后 218/218 + 4/4 通过。

## 4. 第二批矩阵强化覆盖情况

- **finalize_resolution 与 pending_ref 校验**：修正全部 5 处 `finalize_resolution(state, advance)` 布尔参数调用，并在 T11 补充过时 `pending_ref` 被拒绝的验证。
- **T04b**：新增完整 `Combat` 工作流缴械 + 反击复现用例，实证捕获 `DEF-CHG384-01`。
- **T07**：补齐重伤 CON 昏迷 → 补刀濒死（HP=0）→ 急救稳住（HP=1 且不自动改 `can_participate`）→ 显式恢复参战 → 单击 `>= max_hp` 死亡。
- **T11 / T12**：补齐 `resolution` 正常复核推进至第 2 轮、过时 `pending_ref` 拒绝，以及强制 `damage` / `constitution` 确认期间 `end_combat` 被拒绝。
- **T14**：补齐真实伤害 + 周期效果落盘后注入崩溃 → 重建 `Store`/`Flow`/`Combat` 实例模拟重启 → 同命令重放幂等 + `continue` 接续不重复扣血/建效果。
- **T15**：补齐持久化后的公开 `effects`、确认卡与 `actors` 隐私检查（无敌方 `hp`/`skills`、无内部伤害公式）。
- **T16**：重写为 6 人 `squad` 完整推进至第 2 轮玩家决策点，验证 `round == 2`、6 人 DEX 顺序及玩家重新获得 `attack`/`pass` 行动权。
