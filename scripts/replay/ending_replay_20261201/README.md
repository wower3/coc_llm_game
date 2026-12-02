# 复跑夹具：ending_flag 三回合验证（2026-12-01）

这套脚本用于**在一个已经跑过的房间里，截断历史、换到新发布包、再复跑几回合**。它起源于 CHG-275 的验证：确认导演填 `ending_flag=1` 时，审阅能带着结局材料核对、结算落 flag、系统派生出"已结案"。

脚本从 `.local/test_results/` 挪到这里，是因为那目录被 `.gitignore` 忽略——而这里面的坑比脚本本身值钱。

## 前置

| 项 | 要求 |
|---|---|
| 数据库 | MySQL 本机 3306，库名 `coc_db` |
| 环境变量 | `COC_PLAYTEST_DB_USER` / `COC_PLAYTEST_DB_PASSWORD`（每次启动都要带，PowerShell 脚本会从用户环境变量里取） |
| Python | 仓库内 `venv/Scripts/python.exe` |
| 运行目录 | **任意**——所有脚本都会自己切回仓库根（`.py` 用 `chdir`，`.ps1` 用 `$PSScriptRoot` 解析），不再要求先 `cd` |

## 脚本

| 脚本 | 作用 | 用法 |
|---|---|---|
| `clone.py` | 把运行中的房间按 `--cutoff` 截断复制成新实例，并将历史**重签到当前发布包** | `python clone.py --source <旧前缀> --target <新前缀> --cutoff 21 --current <持当前包的前缀> [--revert-location x,y,z]` |
| `launch_scene29.ps1` | 起 15801 实例（scene29，harness v35） | 直接执行；日志写本目录 `scene29.log` |
| `launch_scene30.ps1` | 起 15802 实例（scene30） | 同上 |
| `run_turn.py` | 发一条玩家指令并等回合结束 | `python run_turn.py 15802 "你已经不在了" 23` |
| `ack.py` | 确认该回合旁白，放行 publication 任务 | `python ack.py 15802 turn-<id>` |
| `report.py` | 回读一回合：材料读取、flag、审阅、正文 | `python report.py <前缀> [turn_id]` |
| `dump.py` | 把一回合证据写成 UTF-8 文件（控制台 codepage 会把中文弄成乱码） | `python dump.py <前缀> <turn_id> out.md` |
| `check_room.py` | 看房间绑定的 bundle/release/版本 | `python check_room.py <前缀> [...]` |
| `client.py` | 极简 HTTP 客户端，被上面几个 import | — |
| `peek.py` | 快速看房间状态与最近 feed | `python peek.py 15802` |

> `client.py` 里的 `ROOM` / `CHAR` / 登录账号是**硬编码**的，换房间要改这两处（`client.py` 和 `report.py` 各有一份 `ROOM`）。

## 典型流程

```powershell
# 1) 克隆：把旧房截到第 21 回合，重签到当前包
python scripts\replay\ending_replay_20261201\clone.py `
  --source coc_pt_pdf_scene27_<hash> --target coc_pt_pdf_scene29_<hash> `
  --cutoff 21 --current coc_pt_pdf_scene29_<hash>

# 2) 起实例（两个独立窗口）
scripts\replay\ending_replay_20261201\launch_scene29.ps1

# 3) 跑回合 → 确认旁白 → 回读证据
python scripts\replay\ending_replay_20261201\run_turn.py 15801 "进入金博尔家" 22
python scripts\replay\ending_replay_20261201\ack.py 15801 <turn_id>
python scripts\replay\ending_replay_20261201\dump.py <前缀> <turn_id> turn22.md
```

## 五个坑（每个都真踩过）

1. **换材料必须整包重建 scenario-copy。** 只改 `source_bundle_hash` 会被判 `game decomposition changed outside its condition fields`，表现为 HTTP 409 `access_conflict`。正确做法是从新包整份重建 decomposition，只保留 `visited` 和允许漂移的 entry/exit。
2. **重签要用真主键。** 拿 JSON 列做 `WHERE` 匹配会静默 0 行——脚本看着成功，实际一条没改。`scenario_releases`、`session_bindings`、每回合回执（`game_events.payload`）、`opening-plan`、`scenario-copy` 五处都要重签。
3. **`jobs` 表不能整表丢。** feed 靠该回合的 narration / publication 任务做校验，丢了整段历史会 503/500。要按 `turn_id` 过滤保留。
4. **旁白不 ack，下一回合不会启动。** publication 任务在等客户端 `/feed/{message_id}/ack`；不 ack 时下回合的导演任务停在 `queued` / `attempts=0`，看起来像卡死。
5. **`inspect.py` 这个名字会和标准库撞车**，导致循环导入。这里的房间检查脚本因此叫 `check_room.py`。

## 证据文件

| 文件 | 内容 |
|---|---|
| `turn22.md` | 第 22 回合（进入金博尔家）：`ending_flag` 未填、未读 `ending`；因"回程是否绕经公墓入口"被审阅退回 6 次 |
| `turn23.md` | 第 23 回合（交代调查结果）：一次通过，仍未填 flag，正文停在托马斯追问"我叔叔呢" |
| `turn24.md` | 第 24 回合（"他已经不在了"）：先 `read_scenario(ref="ending")`、`ending_flag:1`、审阅包 11599B 含结局全文、回执 flag=1、派生结案 `turn-196fc554…` |

## 已知限制

- 克隆出来的房间绑的是**克隆当时**的发布包；之后再换包，克隆房同样会起不来，得重新克隆。
- 原始旧房 `scene27` 仍绑旧哈希 `5558b68e…`，不可重启——要复跑只能走 `clone.py` 另起一局。
