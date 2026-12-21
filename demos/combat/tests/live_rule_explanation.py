"""Opt-in real director explanation probes; preserve actual text for review."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from demos.combat.src.app import create_app
from demos.combat.tests.rules_audit import Audit
from demos.combat.src.weapons import RULE_EXPLANATIONS


def run():
    base = ROOT / "demos/combat/results/local"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:6]
    target = base / ("CHG323_explanations_" + stamp + ".json")
    app = create_app(target.with_suffix(".sqlite3"))
    report = {"task": "CHG323", "runtime_hashes": Audit.hashes(), "source": "actual_model_ASGI_rule_questions_no_action", "cases": []}
    for name, message in (
        ("dodge", "我只问规则，不选择回应也不掷骰：我闪避常规成功，对方攻击困难成功，我躲开了吗？闪避是不是格斗的一种专长？"),
        ("fight_back", "我只问规则，不选择回应也不掷骰：反击和攻击同一成功等级时谁赢？如果我用小刀反击打出极难或大成功，会不会穿刺或取最大伤害？"),
    ):
        with TestClient(app) as client:
            r = client.post("/api/new", json={"mode": "model", "opening": "defend", "loadout": "knife"})
            r.raise_for_status(); before = r.json()
            body = {"command_id": "rule_" + uuid4().hex, "expected_version": before["version"], "action": "message", "message": message}
            r = client.post("/api/action", json=body);r.raise_for_status();after = r.json()
            entry = after["history"][-1]
            refs = entry.get("rule_refs", [])
            expected_ref = "melee_dodge" if name == "dodge" else "melee_fight_back"
            expected_text = "\n\n".join("**"+RULE_EXPLANATIONS[ref]["title"]+"**\n\n"+RULE_EXPLANATIONS[ref]["text"] for ref in refs)
            case = {"name": name, "request": body, "public": after, "reply": entry["text"],
                "structural_passed": not after["paused"] and not after["rolls"] and after["confirmation"] is None and after["pending_ref"] == before["pending_ref"],
                "canonical_rules_passed": expected_ref in refs and entry["text"] == expected_text}
            case["replay_equal"] = client.post("/api/action", json=body).json() == after
            report["cases"].append(case)
            target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"case": name, "calls": after["model_calls"], "structural_passed": case["structural_passed"], "canonical_rules_passed": case["canonical_rules_passed"], "reply": case["reply"]}, ensure_ascii=False), flush=True)
    report["runtime_unchanged"] = report["runtime_hashes"] == Audit.hashes()
    report["model_calls"] = sum(c["public"]["model_calls"] for c in report["cases"])
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["passed"] = all(c["structural_passed"] and c["canonical_rules_passed"] and c["replay_equal"] for c in report["cases"])
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"file": str(target), "calls": report["model_calls"], "passed": report["passed"]}, ensure_ascii=False), flush=True)
    return report["passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser();parser.add_argument("--live", action="store_true", required=True);parser.parse_args()
    raise SystemExit(0 if run() else 1)
