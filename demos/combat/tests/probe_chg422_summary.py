"""Compare summary requests only. Run from root with -m and an unused results folder.

--live replays one model request to warm the prefix, then asks for two summaries.
Never executes tools or changes the recorded game.
"""
import argparse
import json
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

from src_test.config.settings import load_settings
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel


SOURCE = Path(__file__).resolve().parents[1] / "results/local/CHG420_api_20261215T063608Z_30845a"
TASK = """现在暂停主持，只整理以上整段历史，供下次主持续接。只返回中文记忆正文，控制在 350 字内，不调用工具。
保留场景与关键约定、玩家意图和实际选择、关键检定及后果、物品归属变化、人物配合与阻碍、结束条件及实际结果。
区分意向、尝试、已经完成的操作和纯叙事。以程序记录为准，正文与记录冲突或缺乏操作支持时明确指出。不要续写，不要输出内部编号、工具协议或思考。"""


def read(name):
    return json.loads((SOURCE / name).read_text(encoding="utf8"))


def build():
    case = read("summary.json")["cases"][0]
    last = read("request_24.json")
    db = sqlite3.connect((SOURCE / "api.sqlite3").as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        game = json.loads(db.execute("select payload from sessions").fetchone()[0])
    finally:
        db.close()
    full = game["append_session"]["messages"]
    assert full[:-2] == last["messages"] and len(full) == 54
    assert len(last["tools"]) == 11 and len(case["steps"]) == 5
    assert all(full[i+1]["tool_call_id"] == msg["tool_calls"][0]["id"]
               for i, msg in enumerate(full) if msg["role"] == "assistant")
    events = [game["results"][key]["text"] for key in game["events"]]
    assert len(events) == 18 and events[7].endswith("取起红旗。")
    # Fixed cuts audited for this fixture: one confirmed jump, one clarification,
    # then two completed rounds. Keep only published prose and executed events.
    previous = []
    cursor = 0
    text = []
    for step, cp, cut in zip(case["steps"], case["checkpoints"], (0, 6, 6, 12, 18), strict=True):
        history = step["response"]["history"]
        assert history[:len(previous)] == previous and not cp["paused"]
        if not previous:
            text.append("开场｜" + history[0]["text"])
            previous = history[:1]
        new = history[len(previous):]
        text.extend("玩家｜" + x["text"] for x in new if x["role"] == "player")
        if cp["action"] == "confirm":
            text.append("玩家点击确认掷骰。")
        text.extend("程序记录｜" + x for x in events[cursor:cut])
        if cp["bell"]:
            text.append("程序记录｜第3轮结束，铜钟响，比赛结束。")
        text.extend("已发布正文｜" + x["text"] for x in new if x["role"] == "keeper")
        previous, cursor = history, cut
    assert len(previous) == 10 and case["checkpoints"][-1]["owner"] == "1"
    ask = {"role": "user", "content": TASK}
    a = last["messages"] + full[-2:] + [ask]
    b = [{"role": "user", "content": "\n\n".join(text)}, ask]
    assert a[:-3] == last["messages"] and a[-1] == b[-1]
    assert all(x["text"] in b[0]["content"] for x in previous)
    return last, a, b


def checked_request(a):
    """Append a factual snapshot without touching any original prefix message."""
    cp = read("summary.json")["cases"][0]["checkpoints"]
    assert [step.get("owner") for step in cp] == [None, None, None, "1", "1"]
    assert cp[-1]["ended"] and cp[-1]["bell"] == 1
    record = "程序持旗快照（依次为五次玩家操作完成后）\n" + " → ".join(
        "领头的参赛者" if step.get("owner") == "1" else "无人" for step in cp)
    return a[:-1] + [{"role": "user", "content": record + "\n\n" + TASK}]


def run(folder, live, check=False):
    last, a, b = build()
    model = CompatibleDirectorModel(replace(load_settings().director, timeout_seconds=180,
                                            max_output_tokens=4096, json_mode=False))
    payload = model.request_payload(last["messages"], last["tools"])
    assert {**payload, "max_tokens": last["max_tokens"]} == last
    assert "tools" not in model.request_payload(b, [])
    print(model.model, "A messages", len(a), "B history chars", len(b[0]["content"]))
    checked = checked_request(a)
    assert checked[:-1] == a[:-1]
    if not live:
        return
    if check:
        if not (folder/"text.json").is_file() or (folder/"checked.json").exists():
            raise ValueError("Expected a completed pair without a follow-up")
        runs = [("checked", checked, last["tools"])]
    else:
        folder.mkdir(parents=True, exist_ok=False)
        runs = [("warm", last["messages"], last["tools"]),
                ("full", a, last["tools"]), ("text", b, [])]
    for key, messages, tools in runs:
        if key == "full":
            time.sleep(4)
        start = time.monotonic()
        reply = model.respond(messages, tools)
        diag = model.last_transport_diagnostics
        info = dict(seconds=round(time.monotonic() - start, 3), model=model.model,
                    input=reply.input_tokens, output=reply.output_tokens, reasoning=reply.reasoning_tokens,
                    hit=diag["prompt_cache_hit_tokens"], miss=diag["prompt_cache_miss_tokens"],
                    proposed=len(reply.tool_calls))
        print(key, info, flush=True)
        assert info["hit"] + info["miss"] == info["input"]
        if key != "warm":
            info["summary"] = reply.content
        with (folder / (key + ".json")).open("x", encoding="utf8") as f:
            json.dump(info, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--check", action="store_true", help="Only run the ownership follow-up")
    args = parser.parse_args()
    run(args.folder, args.live, args.check)
