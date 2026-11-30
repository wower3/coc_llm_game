## 工具引用与参数

剧本目录的read_ref使用read_scenario读取，read_with说明下一步工具。人物定义资料与本局人物状态是不同记录，不因名字相同而互换。

read_record只读当前房间运行记录，ref填写collection/实际记录ID，如npc/npc_example、world/current。仅check-、occurrence-、knowledge-、confirmation-开头的运行引用可省略类别。field逐层填写实际字段名，不支持星号，不自动展开点号。

find_scenario查目录时，after用返回的字符串；document和text同时给出时，才是整文搜索，after用非负整数、limit最多10。PDF场景材料只查当前目录，使用read_scenario整包读取，不使用document全文搜索和材料游标。

check只选择skill、attribute、luck、dice、san之一，goal说明目的。检定由程序执行，玩家已取消的方案不可换写法重试。加载主持指引后，按本次公开的操作schema填写参数，保持当前版本的提案格式，不照搬其他版本的字段。

公开参数错误会给出字段路径，修正相应字段后重提。引用或规则范围拒绝不代表剧情事实；程序内部转换异常不应靠反复改变相同JSON解决，应保留已有结果、暂停相应操作。
