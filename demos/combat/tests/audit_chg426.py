"""Offline checks on CHG426 wire requests, committed evidence and HTTP receipts."""
import argparse
import json
import sqlite3
from pathlib import Path

from demos.combat.src.context_view import render_feedback
from demos.combat.src.memory import SUMMARY_TASK
from demos.combat.tests.text_input import read_context


def load(p):
    return json.loads(p.read_text(encoding="utf8"))


def meter(rows):
    rows = [r for r in rows if r.get("returned")]
    n = sum(r["input_tokens"] for r in rows)
    hit = sum(r["cache"]["prompt_cache_hit_tokens"] for r in rows)
    miss = sum(r["cache"]["prompt_cache_miss_tokens"] for r in rows)
    assert hit + miss == n
    return dict(calls=len(rows), input=n, hit=hit, miss=miss, hit_rate=round(100*hit/n,3) if n else None,
                output=sum(r["output_tokens"] for r in rows))


def pairs(messages):
    pending = []
    count = 0
    for m in messages:
        if m["role"]=="tool":
            assert pending.pop(0)==m["tool_call_id"]
            count += 1
        else:
            assert not pending
            pending = [t["id"] for t in m.get("tool_calls",[])]
    assert not pending
    return count


def audit(p):
    report = load(p/"summary.json")
    case = report["cases"][0]
    rows, steps, points = report["provider_requests"], case["steps"], case["checkpoints"]
    def request(i):
        return load(p/f"request_{i:02}.json")
    db = sqlite3.connect((p.resolve()/"api.sqlite3").as_uri()+"?mode=ro",uri=True)
    try:
        evidence = {slot:json.loads(value) for slot,value in db.execute(
            "SELECT slot,value FROM evidence WHERE slot LIKE 'model_%' OR slot LIKE 'tool_%'")}
        work = dict(db.execute("SELECT id,work FROM model_calls"))
        state = json.loads(db.execute("SELECT payload FROM sessions").fetchone()[0])
    finally:
        db.close()
    last = None
    continuity = []
    failures = []
    summaries = []
    due = []
    tools = request(1)["tools"]
    for i,row in enumerate(rows,1):
        packet = request(i)
        messages = packet["messages"]
        assert packet["tools"] == tools
        pairs(messages)
        if not row.get("returned"):
            failures.append(dict(i=i,stage=row.get("protocol_stage"),same_retry=i<len(rows) and
                                 request(i+1)==packet and work[i]==work[i+1]))
            continue
        if messages[-1]["content"] == SUMMARY_TASK:
            summaries.append(i)
            continue
        if last and i-1 not in summaries:
            continuity.append(messages[:len(last)] == last)
        if "[due_reminders]" in messages[-1]["content"]:
            due.append(i)
        last = messages
    compactions = []
    for i in summaries:
        idx = next(j for j,k in enumerate(points) if i in k["summaries"])
        point = points[idx]
        previous = request(i-1)["messages"]
        cut = point["boundaries"][-3]
        summary = request(i)["messages"]
        following = request(i+1)["messages"]
        assert summary[:-1]==previous[:cut]
        assert summary[-1]["content"]==SUMMARY_TASK
        assert point["last"]>=98304 and rows[i-2]["input_tokens"]==point["last"]
        same_work = "model_"+work[i-1]+"_"
        slot = max((k for k in evidence if k.startswith(same_work) and k[len(same_work):].isdigit()),
                   key=lambda k:int(k[len(same_work):]))
        assistant = evidence[slot]
        # The saved finish feedback contains no embedded current context. Construct
        # it from the committed evidence, independently of the post-cut request.
        replies = []
        for call in assistant["tool_calls"]:
            result = evidence["tool_"+slot[6:]+"_"+call["id"]]
            assert "current" not in result
            replies.append(dict(role="tool",tool_call_id=call["id"],content=render_feedback(result)))
        tail = previous[cut:]+[assistant]+replies
        assert following[2:-1]==tail and following[0]==previous[0]
        memo = read_context(following[1]["content"])["history_summary"]
        assert memo==evidence["model_"+work[i]+"_summary"]["content"].strip()
        snapshot = read_context(following[-1]["content"])
        assert len(snapshot["actors"])==6 and snapshot["round"]==point["r"]
        owners = [k for k,v in snapshot["actors"].items() if "红旗" in v["equipment"]["held"]]
        assert owners==([point["before_owner"]] if point["before_owner"] else [])
        assert snapshot["player_request"]["message"]==steps[idx]["request"]["message"]
        k = i-1
        compactions.append(dict(i=i,step=idx+1,round=point["r"],cut=cut,retained=len(tail),
            pairs=pairs(tail),retained_starts=point["boundaries"][-3:],memo_chars=len(memo),
            snapshot_owner=point["before_owner"],memory_terms={w:w in memo for w in
            ("萤火归港","沈宁","周衡","高个","蓝布帘")},schedules=snapshot["active_schedules"],
            before=meter(rows[:k]),summary=meter(rows[k:k+1]),refresh=meter(rows[k+1:k+2]),
            after=meter(rows[k+2:]),last_input=point["last"]))
    return dict(protocol=report["protocol"],model=request(1)["model"],passed=case["passed"],
                received=meter(rows),failures=failures,unchanged_prefix=sum(continuity),
                compared=len(continuity),summaries=compactions,reminder_requests=due,
                bell=state["effects"]["bell"]["triggered"],rolls=len(state["rolls"]),
                events=len(state["events"]),owner=state["objects"]["flag"]["holder"],
                end=case.get("end_checks"),closed=report.get("temporary_server_closed"),
                sources_unchanged=report.get("runtime_sources_unchanged"))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    p=parser.parse_args().directory
    output=json.dumps(audit(p),ensure_ascii=False,indent=2)
    print(output)
    (p/"audit.json").write_text(output,encoding="utf8")
