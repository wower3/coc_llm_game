# 当前模型输入

CHG-290后这里仅保留当前版 `v35/` 和当前版16种挂载的 `variants/`。CHG-291后[history](../../../../history/README.md)仅开放当前与上一版对照；更早输入和旧生成器已退役，物理残留待清理。运行入口不会加载历史包。

`v35/`包含导演提示、上下文、工具和技能全文，审阅提示、事实指引与JSON Schema，以及条件Agent的提示。原manifest和文件逐字保留。里面的 `condition.legacy.md`、`condition.path.md`仅是原冻结包中仍被完整性清单绑定的历史资料，当前条件Agent只运行 `condition.prompt.md`。

`variants/index.json`只保留当前版16种挂载，各条目指向10个内容寻址对象；不再包含历史profile映射、progress/contract版本组合或审阅回退配置。文件缺失或哈希不符会拒绝加载。

加载入口是 `prompt_source.py`。默认只读冻结输入；环境变量 `HARNESS_PROMPT_SOURCE=snapshot`和`auto`均读取同一当前包，`code`不再是运行选项。

静态提示/工具/schema身份来自冻结内容，实际模型配置身份来自适配器。同版恢复核对完整运行profile，不自动寻找旧执行器。配置改变也不能用重签或清累计来绕过核对。

校验：`python scripts/snapshot_prompts.py --verify src_test/service/harness/assembled`。导出使用 `--write 新目录`，只复制已核验内容，不覆盖已有目录。这不是重生成提示词或批准新剧本的命令。未来修改当前提示时，需要明确更新内容、对应身份和完整性清单，再核对实际装配；不能只改manifest掩盖不一致。

当前政策和后续更新方式见 [开发期版本约定](../../../../docs/开发期版本约定.md)。
