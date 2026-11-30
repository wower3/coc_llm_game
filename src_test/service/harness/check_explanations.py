"""Public roll explanations; source-bound validation is retained for legacy work."""

from src_test.domain.game.director_actions import ActionRejected
from src_test.service.confirmed_rolls import TurnRolls


FIELD_LABELS = {
    "library_use": "图书馆使用", "spot_hidden": "侦查", "listen": "聆听", "psychology": "心理学",
    "strength": "力量", "constitution": "体质", "size": "体型", "dexterity": "敏捷",
    "appearance": "外貌", "intelligence": "智力", "power": "意志", "education": "教育", "luck": "幸运",
}


def is_push(explanation):
    return explanation is not None and bool(explanation.push or explanation.pushed_from)


def pushable(plan):
    if plan.kind != "percentile" or plan.field.kind not in ("skill", "attribute"):
        return False
    key = plan.field.key
    return not (key in {"dodge", "brawl", "handgun"} or key.startswith(("fighting", "firearms")))


def validate_push(work, turn, record, request, explanation):
    if explanation is None or explanation.pushed_from is None:
        return
    parent_id = explanation.pushed_from
    parent = work.checks.get(turn.session_id, parent_id)
    if (parent_id not in record.exposure.check_ids or parent is None
            or parent.character_id != turn.character_id or parent.user_id != turn.user_id
            or parent.request.hidden or parent.outcome.passed is not False
            or not pushable(parent.request.plan) or not pushable(request.plan)
            or not explanation.reason or not explanation.risk):
        raise ActionRejected("push_requires_read_failed_public_check")
    parent_turn = work.turns.get(turn.session_id, parent.turn_id)
    if parent_turn is None or (parent.turn_id != turn.turn_id and parent.applied_state_version is None):
        raise ActionRejected("push_source_not_committed")
    _, prior = TurnRolls.read(work, parent_turn)
    original = next((item for item in prior.operations if item.request.action_id == parent.request.action_id), None)
    if original is not None and original.explanation is not None and original.explanation.pushed_from:
        raise ActionRejected("pushed_check_cannot_be_pushed_again")
    used = work.states.get(turn.session_id, "director", "push-" + parent_id)
    if used is not None and used.payload.get("action_id") != request.action_id:
        raise ActionRejected("failed_check_already_pushed")


def mark_push(work, turn, request, explanation, check):
    if check is None or explanation is None or explanation.pushed_from is None:
        return
    key = "push-" + explanation.pushed_from
    row = work.states.get(turn.session_id, "director", key)
    if row is None:
        work.states.put(turn.session_id, "director", key,
                        {"action_id": request.action_id, "check_id": check.check_id}, expected_version=None)


def confirmation_prompt(label, explanation, *, required=False):
    if explanation is None:
        return f"需要进行{label}，请掷骰。" if required else f"是否进行{label}？"
    for key, name in FIELD_LABELS.items():
        label = label.replace(key, name)
    lines = [f"行动：{explanation.goal}"]
    if explanation.reason:
        lines.append(f"缘由：{explanation.reason}")
    lines.append(f"检定：{label}" + ("（孤注一掷）" if is_push(explanation) else ""))
    if explanation.risk:
        lines.append(("若再次失败：" if is_push(explanation) else "失败风险：") + explanation.risk)
    lines.append("这项判定已触发，请掷骰；未处理时调查会暂停。" if required else "是否进行本次检定？")
    return "\n".join(lines)


def cancelled_result(explanation):
    if explanation is None:
        return {"status": "cancelled"}
    text = f"玩家没有同意「{explanation.goal}」的本次检定，没有掷骰，结果未判定。"
    if is_push(explanation):
        text += "此前的首次失败仍保留；没有执行孤注一掷，不施加其再次失败的后果。"
    text += "保留此前实际发生的事，交回玩家决定下一步；不得换参数或转暗骰执行被拒绝的同一判定。"
    return {"status": "cancelled", "text": text}
