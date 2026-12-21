# 当前Harness的构建与更新

统一入口为 [scripts/harness_bundle.py](../scripts/harness_bundle.py)。2026-12-21，CHG509a 已启用导演47／审阅26／条件v2。当前和上一版以版本登记为准。

## 源文件与实际运行包

[current_inputs.json](../src_test/service/harness/current_inputs.json)列出当前导演、审阅、事实摘要、条件提示与Skill来源。提示正文在`prompts/`，工具参数和结果Schema来自程序实际解析使用的类型定义。平铺装配在[current_composition.py](../src_test/service/harness/current_composition.py)，源稿对照默认按 current_release.json 读取导演和审阅版号，构建下一版时使用候选身份。装配不构造历史Runner、不执行旧版本阶梯、不连接模型或数据库。

程序运行读取已启用的冻结包。源稿是下一次构建的输入，修改源稿不会宣称已生效。版本及包位置统一登记在[current_release.json](../src_test/service/harness/current_release.json)，`versions.py`只读取该登记并提供各入口共用的常量；无需逐个修改启动器、保存点工具或角色默认值。

新包包含导演提示、默认上下文、工具、Skill及结果Schema，审阅提示、事实摘要说明、工具范围和实际返回Schema，条件提示及结果Schema，以及16种挂载组合和内容寻址对象。对象、文件、身份及主manifest互相绑定。基础上下文、摘要记忆、可选正文和正文审阅也冻结为辅助文本；记忆额度仍按实际配置动态拼入。

候选还记录源文件及程序契约指纹、构建基于的当前登记、完整文件清单。模型接口配置、密钥和数据库资料不进入候选。旧v35保持原包逐字不变，原来未冻结的辅助文本仍按原方式读取；启用新构建包后使用其辅助文本。准备模型继续使用固定文件名的当前拆解方法，按原人工确认流程管理，不与Harness构建混为一个剧本发布动作。

`.local/harness_candidates/`、启用锁和未完成的临时包/登记已纳入Git忽略，候选证据保留在本机，不因收尾提交而清理。成功启用的正式包及当前登记按代码变更一同审查提交。

## 日常操作

在项目目录执行，候选目录必须是新目录。`next`只是示例，可换成任务编号。

```powershell
# 从当前源文件构建下一版候选；版本自动为当前+1
.\venv\Scripts\python.exe -X utf8 scripts/harness_bundle.py build --output .local/harness_candidates/next

# 查看实际输入差异，并核对候选、16组合、Schema、来源和当前登记
.\venv\Scripts\python.exe -X utf8 scripts/harness_bundle.py diff .local/harness_candidates/next
.\venv\Scripts\python.exe -X utf8 scripts/harness_bundle.py verify .local/harness_candidates/next

# 运行适用检查；主装配改动运行全量离线回归
.\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests

# 检查通过后选择该候选
.\venv\Scripts\python.exe -X utf8 scripts/harness_bundle.py activate .local/harness_candidates/next
```

`verify`是结构与来源检查，不是模型语义评估，也不代替回归。涉及新主持语义时仍从独立保存点派生测试；剧本变更仍须同版审阅和用户确认。入口不会自动调用模型或推进房间。

`diff`列出导演/审阅/条件实际输入变化。新Harness代号使新导演身份明确区分于旧版；审阅内容、Schema或默认上下文变化时自动更新审阅组件代号，组件数字不要求与Harness发行号相同。存储线保留，修改存储格式须单独实施迁移。

核验当前包从源文件复现时可用`build --version 41`（41替换为当前登记）。相同当前输入的`activate`返回无需切换；当前输入有变化时拒绝覆盖原版，要求构建下一版。

## 启用与失败边界

1. 启用取得独占锁，重新验证源文件与当前登记。来源变化、候选修改、缺文件、多文件、身份或Schema不符，在切换前拒绝；只修哈希也不能绕过与当前源装配的比对。
2. 候选复制到新的包目录，临时目录校验后改名为完整目录，不覆盖现用包。复制或校验中断时登记保持，残留临时目录不可选。
3. 最后原子替换一份`current_release.json`。新包成为当前、原当前成为上一版；更早包退出选择，不新增跨版本恢复。目录里的只读残件不表示又开放历史版本。
4. 登记替换前失败，旧版仍可使用，完整新包可供重试。并发启用被锁拒绝；若强行结束进程留下锁，须确认没有启用操作再人工处理，不按超时猜测并删除别人的锁。
5. 启用后重启相关服务及Worker。已运行进程固定于启动版本，不热切换在途回合。旧版或其他配置在途记录保留，不自动跨版接续；先收尾旧轮，或由已完成保存点建立新测试局。
6. 新包启动核对程序契约来源。启用后又修改程序类型或实现，会拒绝将新代码与旧包混用，应重建下一版。编辑未启用的提示源稿不改变当前冻结提示。

入口不重启服务、不改剧本、不重签确认材料、不迁移房间、不重置骰点、不更换默认保存点。当前与上一版对照读取跟随同一登记；旧生成器和协议模拟不恢复为运行入口。

此前81目标的自动删除请求曾被拒绝，后由用户在本机手动清理，CHG-297已核验文件状态。拒绝历史保留，不再把该批清理列为未完成。构建入口本身仍只负责登记及新增包，不擅自删除旧目录、房间或来源依赖。

实现见[bundle_builder.py](../src_test/service/harness/bundle_builder.py)，隔离验证见[test_harness_bundle.py](../tests/test_harness_bundle.py)，结果见[本轮报告](./验收报告/CHG294_统一Harness构建.md)。
