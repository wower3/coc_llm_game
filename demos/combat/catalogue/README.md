# 武器战斗资料层

CHG332当前：Demo0.6.0已接MySQL启动只读快照，Agent/Engine共用同一份定义、修订和指纹；15项普通近战原型可执行，90条拒绝。无新增Agent查询工具。[验证报告](../results/CHG323_资料接入与全面验证.md)。

CHG322当前资料coc7-reference-20261206-r2：用户批准的10条裁定已应用；现有核心清单剩0条，裁定推断与官方原文分开标识。[交付报告](../results/CHG322_裁定应用交付.md)。

CHG319：MySQL `combat_weapon_profiles` 保存规范化武器定义；查询与人物当前可信技能组合，不把命中率固定在武器记录中。完整字段、来源和待核项见[阅读表](../docs/武器战斗属性表.html)及[说明](../docs/武器战斗属性表.md)。

- `schema.sql`：49列（48定义字段＋更新时间），不改旧 `weapons`。
- `data/adjudications.json`：当前有效的用户批准裁定，绑定原审阅JSON；作为资料生成输入，不直接交给安装器。
- `definitions.py`：规范化、明确名称匹配、逐字段来源、指纹与校验。冲突不静默抹平。
- `data/legacy_reviewed_bindings.json`：旧已核绑定作为资料规范化来源保留，运行引擎不读取。
- `data/weapon_profiles.json`：105条已验证安装种子/离线导出，不是另一份运行时权威。
- `data/official_matches.json`、`official_weapon_cells.json`、`handbook_fields.json`：可复核的来源映射与事实属性；`source_registry.json`列来源和边界。
- `repository.py`：参数化只读搜索、按ID读取、当前人物模式专长取值；安装只新增缺失行，相同内容可重放，不同内容明确拒绝覆盖。
- `cli.py`：显式安装、核验、查询、取值与不覆盖旧文件的导出。
- `build_docs.py`：从已验证导出和schema生成HTML/Markdown阅读快照，离线运行，无模型/数据库/房间操作。

## 查询

在项目根目录执行：

```powershell
.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli verify
.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli search 手枪
.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli get weapon_030
.\venv\Scripts\python.exe -X utf8 -m demos.combat.catalogue.cli check-inputs weapon_066 --actor <当前可信人物.json> --mode full_auto
```

人物输入结构示意：

```json
{"revision": 8, "skills": {"brawl": 80, "axe": 35, "handgun": 45, "rifle_shotgun": 70, "submachine_gun": 25}}
```

查询单发取`rifle_shotgun=70`，自动射击取`submachine_gun=25`。后端应提供已批准的当前人物状态，不能把客户端自报技能作为权威。缺少专长不自动回退斗殴或基础几率。当前技能可超过100，但现行0.4.2执行器的取值约束未因此改变。

## 边界与维护

资料层已接当前执行器，没有新增Agent查询工具；90种剩余武器规则未实现。人物持有、余弹、技能变化、STR/SIZ属于当前人物/装备实例；查询不授权行动或掷骰。当前执行从同一份可信当前状态取值，确认卡与实际执行共用保存的计划，定义或人物改变后重新判断旧计划。

CHG320用户已明确以官方为准：六条官方/转录差异采用官方值，转录保留对照，不再待核。CHG322另将用户批准的10条裁定应用，现有核心待核清单归零；另有预留属性尚未核实。详见阅读表；不能把空值当零、把NULL穿刺当false。原`penetration`语义未核，只在原始行留存，不作穿刺/射速依据。普通七版与Pulp/旧版数值不混用。

今后修改数据须补依据、逐项核对、生成新快照并验证指纹；安装器不会覆盖已有不同记录。显式修订入口`replace_document`要求提供全部旧记录指纹，事务核对后整版更新；来源或内容已经被其他修改改变时整版取消，相同新版可重放。不能为了升级清空表或改旧`weapons`。当前Demo使用MySQL不可变快照；重剑已采用新定义impaling=false，程序与真实模型回归通过。运行中不热替换，旧profile不重签。


五种爆炸物的可穿刺值连同`conditional_impaling`适用条件保存，`check_inputs`通过`rule_constraints`和`mode_conditions`返回；调用者不能丢掉条件只看布尔值。查询没有掷骰/行动权限，当前执行器不支持爆炸，不据此声称已完成爆炸结算。
