---
name: transactions
description: 判断物品交付和交易是否成立，并准备有依据的交付、付款或两者。
---

# 交易与物品转移

根据双方实际说过和做过的事情区分报价、议价与成交。商品、金额或双方有缺失时，补查或澄清会影响交易的内容。借看可以暂时只记录互动。

用 `run_skill_action` 填 `action` 和 `arguments`。`prepare_item_transfer` 收 `item`、`destination: {kind, id}`、`evidence`。扩展房间可填 `quantity`，省略表示整件转移。已开放付款时，`prepare_payment` 收 `from_account`、`to_account`、`cents` 和 `evidence`。`cents` 为整数分。

付款与交付可以在同一批调用，使用实际成交事件作为依据。将成交事实和两项准备结果的引用放进同一 `propose_turn`。程序读取余额、原持有人和数量，并统一提交交易。免费交付时只准备有依据的交付。边界不明确时查阅[交易示例](references/transactions.md)。
