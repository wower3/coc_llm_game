"""Task-specific Director tools that adapt to the existing settlement intents."""

from typing import Annotated

from pydantic import Field, JsonValue, StringConstraints

from src_test.domain.game.capabilities import Amount, Positive
from src_test.domain.game.contracts import Contract, DefinitionID, RecordID, Text
from src_test.domain.game.room_state import ItemHolder


class EvidencedAction(Contract):
    evidence: Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=12)]


class ItemTransfer(EvidencedAction):
    item: RecordID
    destination: ItemHolder

    def state_arguments(self):
        return {"kind": "transfer_item", "target": self.item, "destination": self.destination,
                "evidence": self.evidence}


class QuantityTransfer(ItemTransfer):
    quantity: Positive | None = None

    def state_arguments(self):
        args = super().state_arguments()
        if self.quantity is not None:
            args.update(kind="transfer_quantity", amount=self.quantity)
        return args


class Payment(EvidencedAction):
    from_account: DefinitionID
    to_account: DefinitionID
    cents: Positive

    def state_arguments(self):
        return {"kind": "transfer_cash", "target": self.from_account, "to_account": self.to_account,
                "amount": self.cents, "evidence": self.evidence}


Audience = Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=8)]


class Disclosure(Contract):
    text: Text
    audience: Audience
    sources: Annotated[tuple[RecordID, ...], Field(min_length=1, max_length=12)]

    def state_arguments(self):
        return {"kind": "disclosure", "text": self.text, "audience": self.audience, "evidence": self.sources}


class KnowledgeGrant(Contract):
    text: Text
    audience: Audience
    source_event: RecordID

    def state_arguments(self):
        return {"kind": "grant_knowledge", "text": self.text, "audience": self.audience,
                "evidence": [self.source_event]}


class TimeAdvance(EvidencedAction):
    minutes: Positive

    def state_arguments(self):
        return {"kind": "advance_time", "amount": self.minutes, "evidence": self.evidence}


class BasicTimeAdvance(TimeAdvance):
    def state_arguments(self):
        return {**super().state_arguments(), "kind": "update_world"}


class EventTimeAdvance(Contract):
    minutes: Positive
    source_event: RecordID

    def state_arguments(self):
        return {"kind": "advance_time", "amount": self.minutes, "evidence": [self.source_event]}


class BasicEventTimeAdvance(EventTimeAdvance):
    def state_arguments(self):
        return {**super().state_arguments(), "kind": "update_world"}


class ConditionChange(EvidencedAction):
    subject: ItemHolder
    condition: DefinitionID
    present: bool
    until: Amount | None = None

    def state_arguments(self):
        return {"kind": "set_condition", "subject": self.subject, "condition": self.condition,
                "present": self.present, "until": self.until, "evidence": self.evidence}


class BasicNPCCondition(EvidencedAction):
    npc: RecordID
    condition: Text
    present: bool

    def state_arguments(self, preview):
        current = preview.npc(self.npc).value.conditions
        if self.present:
            conditions = current if self.condition in current else (*current, self.condition)
        else:
            conditions = tuple(condition for condition in current if condition != self.condition)
        return {"kind": "update_npc", "target": self.npc, "conditions": conditions, "evidence": self.evidence}


class NPCMove(EvidencedAction):
    npc: RecordID
    location: DefinitionID | None

    def state_arguments(self):
        return {"kind": "update_npc", "target": self.npc, "location": self.location, "evidence": self.evidence}


class WorldLocation(EvidencedAction):
    location: DefinitionID

    def state_arguments(self):
        return {"kind": "update_world", "location": self.location, "evidence": self.evidence}


class StateValue(EvidencedAction):
    npc: RecordID | None = None
    key: DefinitionID
    value: JsonValue

    def state_arguments(self):
        args = {"kind": "update_world", "variables": {self.key: self.value}, "evidence": self.evidence}
        if self.npc is not None:
            args.update(kind="update_npc", target=self.npc)
        return args


Goal = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class SpendMagic(Contract):
    goal: Goal
    points: Amount

    def resource_arguments(self):
        return {"kind": "magic_spend", "goal": self.goal, "points": self.points}


class ClaimReward(Contract):
    goal: Goal
    policy: DefinitionID

    def resource_arguments(self):
        return {"kind": "claim_reward", "goal": self.goal, "target": self.policy}


ATOMIC_GROUPS = {
    "transactions": {
        "prepare_item_transfer": (QuantityTransfer, "准备转移一件物品或指定数量。省略数量时转移整件。"),
        "prepare_payment": (Payment, "准备付款。金额用分，账户余额由程序读取。"),
    },
    "knowledge_sharing": {
        "prepare_disclosure": (Disclosure, "准备向指定角色披露，引用已发生的来源事件。"),
        "prepare_knowledge_grant": (KnowledgeGrant, "为指定角色登记一条有实际来源的知识。"),
    },
    "scene_state": {
        "prepare_time_advance": (TimeAdvance, "准备推进给定分钟数。"),
        "prepare_condition_change": (ConditionChange, "准备添加或移除一项已配置的角色或 NPC 条件。"),
        "prepare_npc_move": (NPCMove, "准备修改 NPC 地点。null 表示离开已知地点。"),
        "prepare_world_location": (WorldLocation, "准备登记已发生事件涉及的新地点。"),
        "prepare_state_value": (StateValue, "准备更新一项状态值。给 npc 则更新该 NPC，否则更新世界。"),
    },
    "rule_resources": {
        "spend_magic": (SpendMagic, "按规则计算魔法值消耗，效果随回合提交。"),
        "claim_reward": (ClaimReward, "按已配置策略计算奖励，效果随回合提交。"),
    },
}

BASIC_ATOMIC = {
    "prepare_item_transfer": (ItemTransfer, "准备转移整件物品。"),
    "prepare_time_advance": (BasicTimeAdvance, "准备记录已过去的分钟数。"),
    "prepare_condition_change": (BasicNPCCondition, "准备添加或移除一项 NPC 状态描述。"),
}
ATOMIC_PREPARATIONS = set().union(*(tools for skill, tools in ATOMIC_GROUPS.items() if skill != "rule_resources"))
RESOURCE_ACTIONS = frozenset(ATOMIC_GROUPS["rule_resources"])
