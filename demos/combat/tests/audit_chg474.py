"""Read-only checks on a completed live_chg474 run. No network or session changes."""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from demos.combat.tests.text_input import read_context


def check(run):
    report = json.loads((run / "report.json").read_text("utf8"))
    assert report["reload_ok"] and report["steps"][-1]["ended"]
    assert len(report["summaries"]) == 1
    summary = report["summaries"][0]
    assert summary["kept"] == 3 and summary["text"].strip()
    with closing(sqlite3.connect((run / "trace.db").resolve().as_uri()+"?mode=ro", uri=True)) as db:
        state = json.loads(db.execute("SELECT payload FROM sessions").fetchone()[0])
        assert "situations" not in state
        # Keep only the last request before and the first request after the summary.
        previous = pending = after = None
        for slot,raw in db.execute("SELECT slot,value FROM evidence WHERE slot LIKE 'request_%' ORDER BY rowid"):
            request = json.loads(raw)
            for tool in request.get("tools", []):
                fn = tool["function"]
                if fn["name"] != "submit_combat_setup":
                    assert "situation" not in json.dumps(fn["parameters"]).lower()
            messages = request["messages"]
            if slot.endswith("_summary"):
                assert pending is None
                pending = messages
            elif pending is None:
                previous = messages
            elif after is None:
                after = messages
    assert previous and pending and after
    cut = summary["cut"]
    assert pending[:-1] == previous[:cut]
    assert read_context(after[1]["content"])["history_summary"] == summary["text"]
    retained = previous[cut:]
    assert retained and retained == after[2:2+len(retained)]
    latest = after[-1]["content"]
    assert "[active_schedules]" in latest and "[actors]" in latest
    assert "[active_situations]" not in latest
    assert all("[history_summary]" not in msg["text"] for msg in report["history"])
    assert summary["text"] not in str(report["history"])
    print("Verified summary boundary, recent turns, refreshed snapshot, schemas and reload.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    check(parser.parse_args().run)
