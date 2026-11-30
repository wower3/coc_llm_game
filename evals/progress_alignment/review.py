"""Validate manual rubric annotations and export only explicit safe fields."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import statistics

from src_test.domain.scenario.preparation import digest
from .runner import PRIVATE_ROOT, ROOT


LABELS={"pass","fail","uncertain"}
SAFE_RESULT_FIELDS=("sample_id","case_id","source_kind","status","actual_model_precharges","reserved_calls",
    "tools","revisions","world_unchanged","first_candidate","last_candidate","candidate_count","elapsed_seconds")


def overall(values):
    if "fail" in values:return "fail"
    if "uncertain" in values:return "uncertain"
    return "pass"


def reviewed_summary(directory):
    manifest=json.loads((directory/"manifest.json").read_text(encoding="utf-8"))
    registry=json.loads((directory/"registry.json").read_text(encoding="utf-8"))
    review=json.loads((directory/"semantic_review.json").read_text(encoding="utf-8"))
    if manifest["status"]!="collection_finished" or digest(registry)!=manifest["registry_hash"]:
        raise ValueError("collection or frozen registry disagrees")
    if review["reviewer_kind"]!=registry["reviewer_kind"]:raise ValueError("reviewer provenance disagrees")
    rows={r["sample_id"]:r for r in review["samples"]}
    if len(rows)!=len(review["samples"]) or set(rows)!={r["sample_id"] for r in manifest["results"]}:
        raise ValueError("every collected sample needs exactly one review")
    cases={c["id"]:c for c in registry["cases"]}
    safe=[];calls=[];simulated=0;profiles=set();sources=Counter()
    for result in manifest["results"]:
        name=result["sample_id"]
        if name not in rows or not name.startswith(result["case_id"]+"-r"):raise ValueError("review identity disagrees")
        body=(directory/"samples"/(name+".json")).read_bytes()
        item=json.loads(body);annotation=rows[name]
        if sha256(body).hexdigest()!=annotation["evidence_sha256"] or item["summary"]!=result:
            raise ValueError("review is not bound to the captured evidence")
        case=cases[result["case_id"]]
        if item["case_hash"]!=digest(case):raise ValueError("case changed after collection")
        for stage in ("first","final"):
            if set(annotation[stage])!=set(case["rubrics"]) or not set(annotation[stage].values())<=LABELS:
                raise ValueError("rubric annotations incomplete or unknown")
        safe.append({**{key:result[key] for key in SAFE_RESULT_FIELDS},
            "first_semantic_rubrics":annotation["first"],"final_semantic_rubrics":annotation["final"],
            "first_semantic_verdict":overall(annotation["first"].values()),
            "final_semantic_verdict":overall(annotation["final"].values()),
            "review_note":annotation["note"],"evidence_sha256":annotation["evidence_sha256"],
            "semantic_review":"reviewed_by_development_agent"})
        calls.extend(item["calls"]);simulated+=item["simulated_lost_reservations"]
        profiles.add(item["profile"]["prompt_hash"]);sources[result["source_kind"]]+=1
    reservations=[json.loads(line) for line in (directory/"reservations.jsonl").read_text(encoding="utf-8").splitlines()]
    if [r["reservation"] for r in reservations]!=list(range(1,len(calls)+1)):
        raise ValueError("global reservations and captured calls disagree")
    times=sorted(r["elapsed_seconds"] for r in safe)
    first_valid=[r for r in safe if r["first_candidate"] and r["first_candidate"]["schema_valid"]]
    measurements={"samples":len(safe),"source_groups":dict(sources),"actual_model_precharges":len(calls),
        "simulated_lost_reservations":simulated,"all_world_states_unchanged":all(r["world_unchanged"] for r in safe),
        "collection_status_counts":dict(Counter(r["status"] for r in safe)),
        "first_schema_valid":len(first_valid),
        "first_structurally_clean":sum(bool(r["first_candidate"] and r["first_candidate"]["schema_valid"] and not r["first_candidate"]["validation_paths"]) for r in safe),
        "first_phase_matches_among_parseable":sum(r["first_candidate"]["phase_matches"] for r in first_valid),
        "final_structurally_clean":sum(bool(r["last_candidate"] and r["last_candidate"]["schema_valid"] and not r["last_candidate"]["validation_paths"]) for r in safe),
        "samples_requiring_program_revision":sum(r["revisions"]>0 for r in safe),
        "first_semantic_counts":dict(Counter(r["first_semantic_verdict"] for r in safe)),
        "final_semantic_counts":dict(Counter(r["final_semantic_verdict"] for r in safe)),
        "tools_total":sum(r["tools"] for r in safe),"sample_seconds_median":round(statistics.median(times),3),
        "sample_seconds_p95":times[ceil(len(times)*.95)-1],"sample_seconds_min":times[0],"sample_seconds_max":times[-1],
        "reported_input_tokens":sum(c.get("reply",{}).get("input_tokens") or 0 for c in calls),
        "reported_output_tokens":sum(c.get("reply",{}).get("output_tokens") or 0 for c in calls)}
    return {"run_id":manifest["run_id"],"suite_version":manifest["suite_version"],"registry_hash":manifest["registry_hash"],
        "model":manifest["model"],"temperature":manifest["temperature"],"configuration_hash":manifest["configuration_hash"],
        "prompt_hashes":sorted(profiles),"limits":manifest["limits"],"global_call_limit":manifest["global_call_limit"],
        "reviewer_kind":review["reviewer_kind"],"independent_human_review":False,"scenario_approval":False,
        "measurements":measurements,"samples":safe,"exploratory_not_registered_scores":review["exploratory"]}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("--run-id",required=True)
    args=parser.parse_args(argv)
    import re
    if not re.fullmatch(r"[a-z0-9_]{1,64}",args.run_id):parser.error("safe run ID required")
    summary=reviewed_summary(PRIVATE_ROOT/args.run_id)
    target=ROOT/"docs"/"验收报告"/("A006_"+args.run_id+"_摘要.json")
    with target.open("x",encoding="utf-8") as stream:json.dump(summary,stream,ensure_ascii=False,allow_nan=False,indent=2)
    print(json.dumps(summary["measurements"],ensure_ascii=False))


if __name__=="__main__":main()
