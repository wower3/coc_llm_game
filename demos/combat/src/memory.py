"""Private action-director transcript. Game state remains authoritative."""
from .context_view import context_update, render_context

COMPRESSION_THRESHOLD = 96 * 1024
KEEP_RECENT_TURNS = 3

SUMMARY_TASK = """暂停主持。只将以上已结束的交互整理成下一段主持使用的中文历史总结，约1500字以内。
合并已有总结，保留关键经过、玩家选择、已执行的后果和未完成的事。
写清仍有效的地形变化、相对站位、掩护、行动限制和待履行的配合约定。以最新变化为准，已解除的限制和已兑现或取消的约定不再列为有效。
区分计划、尝试、已执行结果和未发布草稿。程序记录优先，矛盾处注明待核实。
当前人物、物品、轮次和定时事项由程序另行提供。仅返回总结正文，不调用工具，不续写，不输出思考过程。"""

FIXED = ("protocol", "request_kind", "rules", "rule_explanations", "weapon_types")


def user(text):
    return {"role": "user", "content": text}


def begin(state, work, current, prompt):
    """One boundary per new action request, never per assistant/tool message."""
    previous = state.pop("director_memory", None)
    if previous is None:
        work["messages"] = [{"role": "system", "content": prompt}, user(render_context(current))]
        work["turn_starts"] = [1]
        return

    messages = previous["messages"]
    starts = previous["turn_starts"]
    request = work["player_request"]
    # Include only history produced outside this transcript (questions, button
    # cancellations and mechanical outcomes), plus the new player's own entry.
    history = state["history"][previous["history_end"]:]
    prior = state["events"][previous["event_end"]:work["result_event_start"]]
    delta = context_update({**previous["view"], "current_command_results": []}, current)
    delta["player_request"] = request
    if history:
        delta["history"] = history
    if prior:
        delta["previous_results"] = [state["results"][ref]["text"] for ref in prior]
    if (previous["input_tokens"] >= COMPRESSION_THRESHOLD and len(starts) > KEEP_RECENT_TURNS
            and request["action"] not in ("confirm", "modify", "wait_round")
            and current["confirmation"] is None):
        work["summary_cut"] = starts[-KEEP_RECENT_TURNS]
        work["new_history"] = history
        work["new_results"] = delta.get("previous_results", [])
    work["turn_starts"] = starts + [len(messages)]
    work["messages"] = messages + [user(render_context(delta, update=True))]


def summarize(agent, sid, work, current, opening):
    """Reuse exactly the old prefix. Never dispatch a summary as a game action."""
    cut = work["summary_cut"]
    messages = work["messages"]
    # Separate evidence slot, same segment budget. A crash reuses the saved reply.
    reply = agent.respond(sid, {**work, "iteration": "summary",
                               "messages": messages[:cut] + [user(SUMMARY_TASK)]})
    memo = (reply.get("content") or "").strip()
    if memo and not reply.get("tool_calls"):
        fixed = {key: current[key] for key in FIXED}
        fixed["opening"] = opening
        fixed["history_summary"] = memo
        # Place the latest snapshot AFTER the old turns so their deltas cannot
        # overwrite the current decision. No early events or old requests here.
        latest = {key: value for key, value in current.items()
                  if key not in FIXED and key not in ("history", "previous_results")}
        latest["history"] = work["new_history"]
        latest["previous_results"] = work["new_results"]
        latest.setdefault("unheld_equipment", [])
        work["messages"] = [messages[0], user(render_context(fixed)), *messages[cut:-1],
                            user(render_context(latest))]
        work["turn_starts"] = [2 + i - cut for i in work["turn_starts"] if i >= cut]
    # Invalid summaries are ignored. The original conversation is still usable.
    for key in ("summary_cut", "new_history", "new_results"):
        work.pop(key)


def finish(state, work, view, input_tokens):
    state["director_memory"] = {
        "messages": work["messages"], "turn_starts": work["turn_starts"],
        "input_tokens": input_tokens, "history_end": len(state["history"]),
        "event_end": len(state["events"]),
        "view": {key: value for key, value in view.items()
                 if (key not in FIXED or key=="weapon_types") and key not in ("history", "previous_results", "player_request",
                                                     "current_command_results")},
    }
