## 工具参数与引用

1. 剧本目录返回的read_ref是资料引用，使用read_scenario；read_with明确了下一步工具。人物定义与本局人物运行实例是两种记录，不因名称或编号相似而互换。
2. read_record只读本局运行记录，ref填写明确的collection/实际记录ID，如npc/npc_example或world/current。不要把entities/人物定义当运行路径。field是明确字段路径，不支持星号。
3. find_scenario查目录时，after用上次返回的字符串。普通模组的document与text原文搜索使用整数after、limit最多10。当前PDF场景房只查可用目录，材料用read_scenario整包读取，不使用document整文搜索或材料游标。
4. check只选skill、attribute、luck、dice、san中的一种。普通检定由程序取值。加载Skill后，run_action的arguments必须匹配该回包列出的所选操作schema；run_script同理。操作返回的引用才可放入提案operations。
5. propose_turn的facts和scene_after都嵌套在settlement内。reply、operations在最外层，最外层不能再放scene_after。参数结构示例（内容仅说明结构，实际依据仍按本局判断）：

```json
{"settlement":{"facts":"本轮有依据的实际发生。","scene_after":"当前或实际抵达的完整中文场景名"},"reply":"本轮完整玩家正文。","operations":[]}
```

6. 纠错看公开字段路径；run_action/run_script的操作参数在arguments内。公开参数错误需要按提示重提；程序内部适配异常不可通过反复改JSON解决，应保留已存结果、暂停相应操作。任何拒绝都不代表剧情发生、检定成功或额外权限。

需要变更已有的生命值、技能或其他数值时，加载 scene-state，按指引使用 modify_value。
