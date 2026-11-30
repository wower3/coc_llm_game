"""Convert private D-006 captures into a standalone, reusable turn replay."""

import argparse
import hashlib
import json
from pathlib import Path
import re


SCHEMA = "coc-turn-flow-1"
PRIVATE_ROOT = Path(".local/agent_evaluations")
CATALOG_NAME = "coc-tool-catalog.html"
TEMPLATE = Path(__file__).with_name("turn_flow.html")


def flow_template():
    parser = TEMPLATE.with_name("vendor") / "markdown-it-15.0.3.umd.min.js"
    return TEMPLATE.read_text(encoding="utf-8").replace("/*__MARKDOWN_RENDERER__*/", parser.read_text(encoding="utf-8"))
ROLES = {
    "director": "导演",
    "semantic_review": "独立审阅",
    "narrator": "叙述",
    "output_review": "输出审阅",
}
MODES = {"provider_default": "默认思考", "low": "低强度思考", "disabled": "关闭思考"}
TOOLS = {
    "find_scenario": "搜索剧本",
    "read_scenario": "读取剧本",
    "read_record": "查阅运行记录",
    "scenario_excerpt": "读取原文摘录",
    "source_range": "读取原文范围",
    "runtime_history": "查询已发生事件",
    "runtime_record": "读取运行记录",
    "check": "申请明骰",
    "combat_check": "申请交锋检定",
    "resource_check": "申请资源检定",
    "hidden_check": "请求暗骰",
    "request_check_confirmation": "申请明骰",
    "calculate_check": "计算检定",
    "propose_turn": "提交回合提案",
    "propose_settlement": "提交结算提案",
    "load_skill": "加载主持 Skill",
    "skill": "加载主持 Skill",
    "read_skill_reference": "读取 Skill 参考资料",
    "run_action": "执行 Skill 操作",
    "run_script": "执行注册脚本",
}
CHECKS = {"check", "combat_check", "resource_check", "request_check_confirmation"}
PROPOSALS = {"propose_turn", "propose_settlement"}
SKILL_LOADS = {"load_skill", "skill"}
LEVELS = {"failure": "失败", "fumble": "大失败", "regular": "普通成功",
          "hard": "困难成功", "extreme": "极难成功", "critical": "大成功"}
ERRORS = {
    "model_or_input_budget": "导演达到调用次数或输入预算",
    "turn_budget_or_deadline": "回合达到预算或时限",
    "tool_budget": "导演达到工具调用上限",
    "revision_budget": "修订额度耗尽",
    "mode_evaluation_budget": "本组评估的模型请求额度耗尽",
}
SENSITIVE = {"reasoning_content", "chain_of_thought", "authorization", "api_key",
             "password", "api_token", "access_token", "receipt_token", "cookie", "set_cookie"}
SECRET_TEXT = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}|\bBearer +[A-Za-z0-9_.-]{12,}", re.I)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def clean(value):
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()
                if key.lower().replace("-", "_") not in SENSITIVE}
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, str):
        return SECRET_TEXT.sub("[已隐藏]", value)
    return value


def decoded(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def panel(title, value, *, format=None):
    return {"title": title, "value": clean(value), **({"format": format} if format else {})}


def prompt_sections(content, headings):
    boundary = r"\n\n(?=## (?:" + "|".join(map(re.escape, headings)) + r")\n)"
    for section in re.split(boundary, content):
        if section.startswith("<system-reminder>"):
            yield panel("模型输入 · Skill 短目录", section, format="markdown")
        else:
            title, newline, body = section.removeprefix("## ").partition("\n")
            if newline:
                yield panel("模型输入 · " + title, body, format="markdown")


DIRECTOR_SECTIONS = (
    "当前场景资料", "主持参考（剧本资料）", "主持备注", "当前状态快照（程序已确认）", "已发生的相关记录",
    "当前调查员已获知", "本轮已执行的检定", "本轮已读取的单项角色数值（自动送审）", "当前可查询引用",
    "本轮可查的状态和事件", "本轮可查剧本材料", "换场使用的中文场景名", "本轮结束场景与连接", "历史摘要（按来源核对）", "其他可用引用", "其他场景资料",
)
REVIEW_SECTIONS = (
    "已确认状态与受众已知", "玩家本轮原话", "本轮可直接引用的材料", "本轮位置核对", "导演拟结算步骤", "拟执行的程序操作",
    "导演拟发正文（全文）", "上一次审阅意见（供对照）", "本次待审候选", "新增证据与事实",
)


def node(lane, tone, title, subtitle, *panels, badge=""):
    return {"lane": lane, "tone": tone, "title": title, "subtitle": subtitle,
            "panels": list(panels), "badge": badge}


def row(kind, *nodes):
    return {"kind": kind, "nodes": list(nodes)}


def state_of(snapshot, turn_id, prefix):
    key = f"{prefix}-{fingerprint(turn_id)}"
    return next((item["payload"] for item in snapshot.get("states", [])
                 if item.get("namespace") == "director" and item.get("entity_id") == key), {})


def fingerprint(value):
    packed = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(packed.encode("utf-8")).hexdigest()


def tool_trace(trace):
    """Bind the durable result code to the recorded tool request fingerprint."""
    active = None
    results = {}
    for item in trace:
        if item["kind"] == "tool_reserved":
            active = item["digest"]
        elif item["kind"] == "tool_result" and active:
            results[active] = item["code"]
            active = None
        elif item["kind"] in {"model_reserved", "model_reply"}:
            active = None
    return results


def choose_calls(all_calls, capture, turn_count, director, review):
    numbers = {str(number) for number in capture.get("call_reservations", [])}
    if turn_count == 1 and not numbers:
        return all_calls, ""
    hashes = {role: {item["digest"] for item in state.get("trace", [])
                     if item["kind"] == "model_reserved"}
              for role, state in (("director", director), ("semantic_review", review))}
    selected = [(role, call) for role, call in all_calls
                if str(call["reservation"]) in numbers or (
                    call.get("request_hash") in hashes.get(role, ())
                    and sum(1 for other_role, other in all_calls
                            if other_role == role and other.get("request_hash") == call["request_hash"]) == 1)]
    if turn_count == 1 and len(selected) == len(all_calls):
        return selected, ""
    if numbers:
        return selected, ""
    if selected:
        return selected, "旧采集按本轮请求指纹定位，未绑定的调用不展示。"
    return [], "该采集没有本轮调用归属，只展示输入及保存的终态。"


def tool_returns(calls):
    results = {}
    for role, call in calls:
        for message in call.get("messages", []):
            if message.get("role") == "tool":
                key = (role, message.get("tool_call_id"))
                results.setdefault(key, (call["reservation"], decoded(message.get("content"))))
    return results


def model_node(role, call, resumed):
    number = call["reservation"]
    reply = call.get("reply") or {}
    requests = reply.get("tool_calls", [])
    result = (requests if requests else decoded(reply.get("content"))) or call.get("error_code") or "没有可展示的回复"
    messages = call.get("messages", [])
    parts = []
    for message in (m for m in messages if m.get("role") == "user"):
        content = message["content"]
        if role == "semantic_review" and isinstance(content, str) and content.startswith(
                ("## 已确认状态与受众已知\n", "## 本次待审候选\n")):
            parts.extend(prompt_sections(content, REVIEW_SECTIONS))
            parts.append(panel("模型输入 · 完整审阅消息", content, format="markdown"))
        elif isinstance(content, str) and "\n\n## 玩家本轮原话\n" in content:
            front, player = content.split("\n\n## 玩家本轮原话\n", 1)
            parts.extend(prompt_sections(front, DIRECTOR_SECTIONS))
            parts.extend((panel("模型输入 · 玩家本轮原话", player, format="markdown"),
                          panel("模型输入 · 合成后的 user 消息", content, format="markdown")))
        elif isinstance(content, str) and content.startswith("## 独立审阅退回本轮候选"):
            parts.append(panel("模型输入 · 审阅退回通知", content, format="markdown"))
        else:
            data = decoded(content)
            if role == "semantic_review" and isinstance(data, dict) and "unapproved_settlement" in data:
                parts.append(panel("模型输入 · 待审候选", data["unapproved_settlement"]))
                for key in ("本轮已执行的检定（可直接引用）", "all_saved_checks", "scoped_input"):
                    if key in data:
                        parts.append(panel("模型输入 · " + ("限域情境与玩家原话" if key == "scoped_input" else key), data[key]))
                parts.append(panel("模型输入 · 完整审阅消息", data))
            else:
                parts.append(panel("模型输入 · 本次情境", content, format="markdown"))
    parts.append(panel("模型输出", result))
    if requests and reply.get("content"):
        parts.append(panel("模型输出 · 同次文本", reply["content"]))
    parts.extend(panel("模型输入 · 系统提示", m.get("content"), format="markdown")
                 for m in messages if m.get("role") == "system")
    if messages:
        parts.append(panel(f"模型输入 · 完整消息序列（{len(messages)} 条）", messages, format="messages"))
    if call.get("tools"):
        tools = [tool if tool.get("type") == "function" else {"type": "function", "function": tool}
                 for tool in call["tools"]]
        parts.append(panel(f"模型输入 · 工具定义（{len(tools)} 个）", tools))
    metrics = {key: val for key, val in {
        "elapsed_seconds": call.get("elapsed_seconds"),
        "input_tokens": reply.get("input_tokens", call.get("prompt_tokens")),
        "output_tokens": reply.get("output_tokens", call.get("completion_tokens")),
        "prompt_cache_hit_tokens": call.get("prompt_cache_hit_tokens"),
        "prompt_cache_miss_tokens": call.get("prompt_cache_miss_tokens"),
    }.items() if val is not None}
    if metrics:
        parts.append(panel("本次请求计量", metrics))
    label = "确认后恢复" if resumed else (
        f"发出 {len(requests)} 个工具调用" if requests else
        "返回判断" if reply else "没有拿到模型回复"
    )
    lane = "director" if role == "director" else "review"
    return node(lane, lane, f"#{number} {ROLES[role]}", label, *parts,
                badge=f'{metrics["elapsed_seconds"]:.2f}s' if "elapsed_seconds" in metrics else "")


def tool_node(tool, role, call, returns, trace, *, confirmation_calls=()):
    name = tool["name"]
    arguments = decoded(tool.get("arguments"))
    code = trace.get(fingerprint(tool))
    sent_to = returns.get((role, tool.get("id")))
    response = sent_to[1] if sent_to else None
    rejected = ((code or "").endswith("_rejected") or
                isinstance(response, dict) and response.get("status") in {"error", "rejected"})
    waits_for_confirmation = (role == "director" and name in CHECKS and sent_to
                              and tool.get("id") in confirmation_calls and not rejected)
    if rejected:
        caption = "工具拒绝请求"
    elif waits_for_confirmation:
        caption = "申请已受理，等待玩家确认"
    elif name in SKILL_LOADS:
        caption = arguments.get("name", name) if isinstance(arguments, dict) else name
    else:
        caption = name
    if waits_for_confirmation:
        result_panel = panel("申请时的状态", f"程序已发起确认，此时尚未掷骰。查看后面的掷骰节点或导演 #{sent_to[0]} 的续接输入获取实际结果。")
    elif sent_to:
        result_panel = panel(f"工具回包 · 随 #{sent_to[0]} 请求返回模型", response)
    else:
        result_panel = panel("程序侧记录", {
            "结果": code or "未捕获可绑定的回包",
            "说明": "后续模型请求中没有这条工具回包。",
        })
    lane = "program"
    tone = ("skill" if name in SKILL_LOADS else "gate" if name in CHECKS
            else "proposal" if name in PROPOSALS else "tool")
    entry = node(lane, tone, TOOLS.get(name, name), caption,
                panel("调用参数", arguments), result_panel,
                badge="拒绝" if rejected else "待确认" if waits_for_confirmation else "SKILL" if tone == "skill" else "")
    entry["returned"] = bool(sent_to)
    return entry


def confirmation_rows(operation, pending):
    rows, resumed = [], False
    decisions = operation.get("confirmations", {})
    outcomes = operation.get("outcomes", {})
    views = {item["roll_id"]: item for item in operation.get("views", [])}
    for step in dict.fromkeys([*outcomes, *decisions]):
        request_id = decisions.get(step)
        if request_id and (step in outcomes or operation.get("cancelled")):
            confirmed = step in outcomes
            label = "同意检定" if confirmed else "取消检定"
            rows.append(row("gate", node("player", "gate", label, "回合暂停 → 测试客户端选择",
                panel("发生了什么", ("客户端同意，程序可以执行这次独立检定。"
                                    if confirmed else "客户端取消了这次检定。")),
                panel("保存的确认记录", {"步骤": step, "选择": "confirm" if confirmed else "cancel",
                                        "确认请求": request_id}), badge="暂停 / 恢复")))
            resumed = True
        elif pending and request_id == pending.get("request_id"):
            rows.append(row("gate", node("player", "gate", "等待确认", "回合停在当前请求",
                                        panel("公开确认请求", pending), badge="暂停")))
        if step in outcomes:
            key = "roll-" + fingerprint([operation["request"]["action_id"], step])
            public = views.get(key, {})
            outcome = outcomes[step]
            level = LEVELS.get(outcome.get("level"), "已完成")
            rows.append(row("roll", node("program", "roll", public.get("label") or "程序执行检定",
                "公开结果，可供导演恢复时使用" if request_id else "规则要求的数值骰由程序执行",
                panel("玩家可见结果", public or {"value": outcome.get("value"), "level": outcome.get("level")}),
                badge=f'{outcome.get("value", "·")} · {level}')))
    return rows, resumed


def build_case(folder, manifest, sample, capture, calls, turn_count, ordinal):
    view, summary = capture["view"], capture["summary"]
    snapshot = capture.get("snapshot_before_ack", {})
    turn_id = view["turn_id"]
    director = state_of(snapshot, turn_id, "director")
    review = state_of(snapshot, turn_id, "semantic-review")
    rolls = state_of(snapshot, turn_id, "turn-rolls").get("operations", [])
    calls, warning = choose_calls(calls, capture, turn_count, director, review)
    returns = tool_returns(calls)
    trace = tool_trace(director.get("trace", []))
    text = capture["input"]["message"]
    rows = [row("input", node("player", "player", "玩家输入", text, panel("原始行动", text)))]
    has_skill = False
    resumed = False
    public_operations = {op["request"]["action_id"]: op for op in rolls
                         if not op["request"].get("hidden")}
    tool_count = 0
    for role, call in calls:
        model = model_node(role, call, resumed and role == "director")
        resumed = False
        tools = (call.get("reply") or {}).get("tool_calls", [])
        if not tools:
            reply = decoded((call.get("reply") or {}).get("content"))
            kind = "verdict" if role in {"semantic_review", "output_review"} and isinstance(reply, dict) else "model"
            if kind == "verdict":
                verdict = reply.get("verdict")
                model["subtitle"] = {"approve": "通过", "revise": "要求修订",
                                     "reject": "拒绝"}.get(verdict, verdict or "返回审阅结论")
            rows.append(row(kind, model))
            continue
        tool_count += len(tools)
        nodes = [tool_node(tool, role, call, returns, trace) for tool in tools]
        names = {tool["name"] for tool in tools}
        kind = ("skill" if names & SKILL_LOADS else "check" if names & CHECKS
                else "proposal" if names & PROPOSALS else "roll"
                if names & {"calculate_check", "hidden_check"} else "query")
        has_skill |= kind == "skill"
        rows.append(row(kind, model, *nodes))
        if kind == "check":
            for tool, entry in zip(tools, nodes):
                args = decoded(tool.get("arguments"))
                if tool["name"] not in CHECKS or entry["badge"] == "拒绝" or not isinstance(args, dict):
                    continue
                goal = args.get("goal")
                if not isinstance(goal, str):
                    continue
                alias = "try-" + fingerprint(goal.casefold())[:24]
                action_id = "action-" + fingerprint([director.get("session_id"), turn_id, alias])
                operation = public_operations.pop(action_id, None)
                if operation:
                    added, answered = confirmation_rows(operation, view.get("pending"))
                    rows.extend(added)
                    resumed |= answered
    settled = summary.get("settlement_count", 0)
    if settled:
        rows.append(row("commit", node("program", "proposal", "提交结算", f"{settled} 次结算已保存",
            panel("已保存的结算摘要", {"结算数": settled, "剧本阶段一致": summary.get("phase_matches")}))))
    consumed = summary.get("test_client_consumed", 0)
    approved = capture.get("approved_messages") or snapshot.get("messages", [])
    narration = [m["payload"]["text"] for m in approved
                 if isinstance(m.get("payload"), dict) and "text" in m["payload"]]
    if narration:
        rows.append(row("output", node("player", "player",
            "玩家收到正文" if consumed else "正文已生成，待签收",
            narration[0], panel("实际正文", "\n\n".join(narration)),
            badge="测试客户端签收" if consumed else "待签收")))
    if view.get("status") == "waiting_input" and not any(
        r["kind"] == "gate" and r["nodes"][0]["title"] == "等待确认" for r in rows
    ):
        rows.append(row("gate", node("player", "gate", "等待确认", "回合停在当前请求",
                                    panel("公开确认请求", view.get("pending")), badge="暂停")))
    if not consumed and summary.get("status") != "waiting_input":
        code = director.get("error_code") or review.get("error_code") or summary.get("status")
        rows.append(row("stop", node("program", "stop", "未签收正文",
            ERRORS.get(code, "本次采集在签收前结束"),
            panel("程序终态", {"code": code, "status": summary.get("status")}))))
    mode = MODES.get(sample.get("mode"), sample.get("mode", "实测"))
    title = f"{mode} · {'已签收' if consumed else '未签收'}"
    if has_skill:
        title = f"历史实测 · Skill · {mode}"
    if turn_count > 1:
        title += f" · 第 {ordinal + 1} 轮"
    protocol = manifest.get("director_semantic_version")
    return {
        "id": f'{folder.name}/{sample["sample_id"]}/{ordinal}',
        "title": title, "source": folder.name, "protocol": protocol, "mode": mode,
        "status": "已签收" if consumed else "待确认" if view["status"] == "waiting_input" else "未签收",
        "note": warning or ("测试客户端执行确认与签收。"
                            if protocol else "历史工具协议。以该次采集中的真实步骤为准。"),
        "metrics": {
            "calls": len(calls), "tools": tool_count, "skills": sum(r["kind"] == "skill" for r in rows),
            "pauses": sum(r["kind"] == "gate" for r in rows),
            "seconds": summary.get("client_ack_seconds") if consumed else summary.get("backend_seconds"),
        },
        "rows": rows,
    }


def read_confirmation_run(folder, mode=None):
    """Project the metered single-turn capture without inventing missing receipts."""
    summary = load(folder / "summary.json")
    case_name = "只报骰点" if summary["result_only"] else "掷骰后继续观察"
    cases = []
    for sample in sorted(summary["samples"], key=lambda sample: list(reversed(MODES)).index(sample["mode"])):
        if mode and sample["mode"] != mode:
            continue
        if not sample.get("journey", {}).get("steps"):
            continue
        label = sample["mode"] + "_" + sample["arm"]
        step = sample["journey"]["steps"][0]
        calls = []
        for role, suffix in (("director", "director"), ("semantic_review", "review")):
            path = folder / "interactions" / f"{label}_{suffix}.json"
            if path.is_file():
                for saved in load(path):
                    calls.append((role, {**saved, **saved["metrics"]}))
        calls.sort(key=lambda item: item[1]["reservation"])
        first = next(call for role, call in calls if role == "director")
        content = first["messages"][1]["content"]
        if "\n\n## 玩家本轮原话\n" in content:
            player = content.split("\n\n## 玩家本轮原话\n", 1)[1]
        else:
            player = json.loads(content)["untrusted_player_input"]
        rows = [row("input", node("player", "player", "玩家输入", player, panel("原始行动", player)))]
        returns = tool_returns(calls)
        confirmations = set(sample.get("confirmation_request_reservations", ()))
        confirmation_calls = {call["messages"][-1]["tool_call_id"] for role, call in calls
                              if role == "director" and call["reservation"] in confirmations
                              and call["messages"][-1]["role"] == "tool"}
        tool_count = 0
        approved_text = []
        for role, call in calls:
            number = call["reservation"]
            resumed = role == "director" and number in confirmations
            if resumed and step.get("confirmations_confirmed"):
                rolls = [decoded(m.get("content")) for m in call["messages"] if m.get("role") == "tool"]
                result = next((item["result"] for item in reversed(rolls) if isinstance(item, dict)
                               and isinstance(item.get("result"), dict) and "check_id" in item["result"]), None)
                rows.append(row("gate", node("player", "gate", "测试客户端同意明骰", "回合暂停并获得确认",
                    panel("确认与续接", {"选择": "confirm", "恢复请求": number,
                                       "续接记录": sample["resume_trace"]}), badge="暂停 / 恢复")))
                if result:
                    level = LEVELS.get(result.get("level"), "已执行")
                    rows.append(row("roll", node("program", "roll", "程序掷骰并保存结果", "沿原工具调用续接导演",
                        panel("实际检定回包", result), badge=f'{result.get("roll", "·")} · {level}')))
            model = model_node(role, call, resumed)
            reply = call.get("reply") or {}
            tools = reply.get("tool_calls", [])
            names = {tool["name"] for tool in tools}
            tool_count += len(tools)
            if tools:
                kind = ("skill" if names & SKILL_LOADS else "check" if names & CHECKS else
                        "proposal" if names & PROPOSALS else "query")
                rows.append(row(kind, model, *(tool_node(tool, role, call, returns, {},
                                                        confirmation_calls=confirmation_calls) for tool in tools)))
            else:
                verdict = decoded(reply.get("content"))
                if role == "semantic_review" and isinstance(verdict, dict):
                    outcome = verdict.get("verdict")
                    model["subtitle"] = {"approve": "通过", "revise": "要求修订", "reject": "拒绝",
                                         "uncertain": "证据不足"}.get(outcome, "返回审阅结论")
                    rows.append(row("verdict", model))
                    if outcome == "approve":
                        review_input = json.loads(call["messages"][1]["content"])
                        approved_text = review_input.get("unapproved_settlement", {}).get("player_text", [])
                else:
                    rows.append(row("model", model))
        consumed = step["test_client_consumed"]
        if step.get("settlement_count"):
            rows.append(row("commit", node("program", "proposal", "提交结算", "程序已保存结算",
                panel("已保存结算", {"结算数": step["settlement_count"], "阶段一致": step["phase_matches"]}))))
        if consumed:
            panels = [panel("客户端签收记录", {"签收数": consumed, "投递状态": step.get("publication_status")})]
            if approved_text:
                panels.append(panel("审阅输入中获批的正文", "\n\n".join(approved_text)))
            rows.append(row("output", node("player", "player", "测试客户端签收正文", "签收已由评估入口记录",
                *panels, badge="已签收")))
        else:
            codes = sample["terminal_codes"]
            caption = ERRORS.get(codes[0], "本次采集在签收前结束") if codes else "本次采集在签收前结束"
            rows.append(row("stop", node("program", "stop", "未签收正文", caption,
                panel("采集终态", {"终止原因": codes, "处理状态": step.get("processing"),
                                   "实际公开骰点数": sample["public_roll_count"]}))))
        mode_label = MODES[sample["mode"]]
        status = "已签收" if consumed else "未签收"
        cases.append({"id": f"{folder.name}/{label}/0", "title": f"{case_name} · {mode_label} · {status}",
                      "source": folder.name, "protocol": summary["director_version"], "mode": mode_label,
                      "status": status, "note": "真实模型调用，确认及签收由测试客户端执行。",
                      "metrics": {"calls": len(calls), "tools": tool_count,
                                  "skills": sum(r["kind"] == "skill" for r in rows),
                                  "pauses": sum(r["kind"] == "gate" for r in rows),
                                  "seconds": step.get("client_ack_seconds" if consumed else "backend_seconds")},
                      "rows": rows})
    return cases


def read_run(folder, mode=None):
    if not (folder / "manifest.json").is_file() and (folder / "interactions").is_dir():
        return read_confirmation_run(folder, mode)
    manifest = load(folder / "manifest.json")
    cases = []
    for sample in manifest["samples"]:
        if mode and sample.get("mode") != mode:
            continue
        sample_id = sample["sample_id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", sample_id):
            raise ValueError("invalid sample ID")
        calls = []
        for role in ROLES:
            path = folder / f"{sample_id}_{role}.json"
            if path.is_file():
                saved = load(path)
                captured = ({**call, **call["metrics"]} for call in saved) if isinstance(saved, list) else saved["calls"]
                calls.extend((role, call) for call in captured)
        calls.sort(key=lambda item: item[1]["reservation"])
        files = []
        pattern = re.compile(rf"{re.escape(sample_id)}_(\d+)_[a-z0-9_]+\.json")
        for path in folder.glob(f"{sample_id}_*.json"):
            match = pattern.fullmatch(path.name)
            if match and not path.stem.endswith("_consumed"):
                files.append((int(match[1]), path))
        turn_count = max(len(files), len(sample.get("result", {}).get("steps", [])))
        for ordinal, path in sorted(files):
            capture = load(path)
            if not capture.get("view", {}).get("turn_id"):
                continue
            cases.append(build_case(folder, manifest, sample, capture, calls, turn_count, ordinal))
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="append", required=True, help="D-006 run folder name (repeatable)")
    parser.add_argument("--mode", choices=MODES, help="filter thinking mode across runs")
    parser.add_argument("--case", action="append", help="filter by case ID (repeatable)")
    parser.add_argument("--name", default="coc-turn-flow", help="private export basename")
    args = parser.parse_args(argv)
    for value in [*args.run, args.name]:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
            parser.error("run and output names may only contain letters, digits, _ and -")
    try:
        cases = [case for run in args.run for case in read_run(PRIVATE_ROOT / run, args.mode)]
        if args.case:
            by_id = {case["id"]: case for case in cases}
            cases = [by_id[case_id] for case_id in args.case]
    except (OSError, ValueError, KeyError) as exc:
        parser.error(f"cannot read D-006 capture ({type(exc).__name__})")
    if not cases:
        parser.error("no captured turn matches")
    data = json.dumps({"schema": SCHEMA, "cases": clean(cases)}, ensure_ascii=False, separators=(",", ":"))
    folder = PRIVATE_ROOT / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / args.name
    template = flow_template()
    versions = {case["protocol"] for case in cases}
    version = next(iter(versions)) if len(versions) == 1 else None
    candidate = f"{Path(CATALOG_NAME).stem}-v{version}.html"
    catalog = candidate if (folder / candidate).is_file() else CATALOG_NAME
    catalog_link = (f'<a class="button import" href="{catalog}">工具、提示词与 Skill</a>'
                    if (folder / catalog).is_file() else "")
    template = template.replace("<!--__TOOL_CATALOG_LINK__-->", catalog_link)
    output.with_suffix(".json").write_text(data, encoding="utf-8")
    output.with_suffix(".html").write_text(
        template.replace("/*__FLOW_DATA__*/{}", data.replace("<", "\\u003c")), encoding="utf-8")
    print(output.with_suffix(".html"))
    print(output.with_suffix(".json"))


if __name__ == "__main__":
    main()
